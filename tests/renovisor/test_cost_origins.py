"""The translator states where the values it hands the cost engine come from, the request's price band source included.

Cost provenance spec §4.5 and D13: a price band the request carries is recorded as a REQUEST value citing the band's
own `source`, which the translator used to drop; an element's area is the request's when the request states it and
the Building's simulated TABULA area otherwise; the floor area that stands in for the living area is the request's.
"""

import pytest

from hisim.economics.provenance import ParameterOrigin, StatedProvenance
from hisim.renovisor.cost_origins import RequestCostBand, RequestCostOrigins
from hisim.renovisor.economics import EconomicContextBuilder
from hisim.renovisor.inventory import InventoryPaths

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
        """Origin REQUEST, the band's source as source text; the subject's override source stays the record's detail."""
        statement = RequestCostBand(100.0, 200.0, "materials.yaml measure_costs").investment_provenance()
        assert statement == StatedProvenance(ParameterOrigin.REQUEST, source_text="materials.yaml measure_costs")

    def test_the_builder_reads_the_keys_the_request_checks(self):
        """The translator and the request's semantic checks read the same two keys."""
        assert (EconomicContextBuilder.COST_MINIMUM_KEY, EconomicContextBuilder.COST_MAXIMUM_KEY) == (RequestCostBand.MINIMUM_KEY, RequestCostBand.MAXIMUM_KEY)
        assert EconomicContextBuilder.COST_SOURCE_KEY == RequestCostBand.SOURCE_KEY == "source"


class TestRequestCostOrigins:
    """`RequestCostOrigins`: the origins of the areas and of the economic context's facts."""

    def test_a_stated_area_is_the_requests(self):
        """The source text names the request field; the detail is what the override source says."""
        statement = RequestCostOrigins.element_area(True, "a.b.area_in_m2", "the element's area as the request states it")
        assert (statement.origin, statement.source_text, statement.detail) == (
            ParameterOrigin.REQUEST, "the calculation request (a.b.area_in_m2)", "the element's area as the request states it",
        )

    def test_an_area_the_request_leaves_out_is_the_buildings(self):
        """The Building scales its TABULA row, which is a simulation output, not a request value."""
        statement = RequestCostOrigins.element_area(False, "a.b.area_in_m2", "the TABULA area")
        assert (statement.origin, statement.source_text, statement.detail) == (ParameterOrigin.SIMULATION_OUTPUT, None, "the TABULA area")

    def test_the_floor_areas_are_the_requests_and_a_purchased_size_only_when_declared(self):
        """Both areas name the conditioned floor area field; the living area says it stands in."""
        origins = RequestCostOrigins.context(False)
        assert set(origins) == {"heated_floor_area_in_m2", "living_area_in_m2"}
        assert origins["living_area_in_m2"].source_text == f"the calculation request ({InventoryPaths.CONDITIONED_FLOOR_AREA})"
        assert origins["living_area_in_m2"].detail == RequestCostOrigins.LIVING_AREA_DETAIL
        assert RequestCostOrigins.context(True)["purchased_sizes_by_subject"].origin is ParameterOrigin.REQUEST


class TestTheBuiltContext:
    """The economic context the builder hands the engine states the origins."""

    def test_a_cost_block_on_the_measure_prices_the_subject_per_square_metre(self) -> None:
        """The frontend copies the price and its source out of the contract; the translator reads no catalogue."""
        builder = _builder(_mockup(), with_cost_block=True)
        # pylint: disable=protected-access
        assert builder._measure_price("external_insulation") == RequestCostBand(100.0, 200.0, "materials.yaml measure_costs IE, a test / a band")
        assert builder._measure_price("windows") is None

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
