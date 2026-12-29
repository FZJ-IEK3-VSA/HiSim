"""The rows of `problems.json` for a refused `--parameters` block: path, code, message, accepted values and order.

A backend branches on the code and shows the message, so this file holds each row whole, for ordinary mistakes and for
keys no file should have. What an accepted block means is `test_staged_parameters.py`.
"""

from decimal import Decimal
from fractions import Fraction
from typing import Any, ClassVar, List, Optional, Tuple

import pytest

from hisim.economics.carriers import EnergyCarrier
from hisim.economics.parameters import EconomicParameters
from hisim.economics.staged_parameters import FinancingKindName, ParameterKeys, ParameterProblem, StagedParameters, SubsidyModeName

pytestmark = pytest.mark.base


class Expected:
    """What several rows share."""

    CARRIERS: ClassVar[Tuple[str, ...]] = tuple(carrier.value for carrier in EnergyCarrier)
    KINDS: ClassVar[Tuple[str, ...]] = tuple(kind.value for kind in FinancingKindName)
    NULL: ClassVar[str] = "null is not accepted; leave the key out to keep what the stages were priced under."


Row = Tuple[str, str, str, Optional[Tuple[Any, ...]]]


def _parse(block: Any) -> StagedParameters:
    """Read a block over stages priced for Ireland at 2024."""
    return StagedParameters.from_mapping(block, EconomicParameters(country="IE", price_basis_year=2024))


def _rows(block: Any) -> List[Row]:
    """The rows of a refused block, each without the leading `parameters` of path and code."""
    parsed = _parse(block)
    assert parsed.parameters is None
    prefix = len(ParameterKeys.ROOT_PATH)
    return [(row.path[prefix:], row.code[prefix:], row.message, row.accepted) for row in parsed.problems]


def _quote(**changes: Any) -> dict:
    """A quote that reads, with some keys changed."""
    return {"stage": 0, "measure_id": "pv", "amount_in_euro": 9000, "source": "an offer", **changes}


class TestOneFault:
    """One mistake, one row, with a message that names the value and no word of Pydantic's."""

    @pytest.mark.parametrize(
        "block, row",
        [
            pytest.param({"horizon_years": "20"}, (".horizon_years", ".horizon_years.invalid", "'20' is not a whole number.", None), id="text for a number"),
            pytest.param({"horizon_years": 0}, (".horizon_years", ".horizon_years.invalid", "0 is below the smallest accepted value 1.", None), id="horizon"),
            pytest.param({"interest_rate": True}, (".interest_rate", ".interest_rate.invalid", "True is not a number.", None), id="boolean interest"),
            pytest.param({"interest_rate": -1.0}, (".interest_rate", ".interest_rate.invalid", "-1.0 is not above -1.0.", None), id="interest"),
            pytest.param({"price_basis_year": True}, (".price_basis_year", ".price_basis_year.invalid", "True is not a whole number.", None), id="boolean year"),
            pytest.param({"country": None}, (".country", ".country.invalid", "None is not a string.", None), id="null country"),
            pytest.param(
                {"subsidy_mode": "partial"},
                (".subsidy_mode", ".subsidy_mode.invalid", "'partial' is not accepted here; state 'full' or 'none'.", tuple(mode.value for mode in SubsidyModeName)),
                id="unknown subsidy mode",
            ),
            pytest.param(
                {"subsidy_mode": 1}, (".subsidy_mode", ".subsidy_mode.invalid", "1 is not accepted here; state 'full' or 'none'.", None), id="number as subsidy mode"
            ),
            pytest.param({"financing": "cash"}, (".financing", ".financing.invalid", "'cash' is not an object.", None), id="text for a block"),
            pytest.param({"financing": {}}, (".financing.kind", ".financing.kind.missing", "'kind' is missing.", Expected.KINDS), id="financing without a kind"),
            pytest.param(
                {"financing": {"kind": "cash", "term_in_years": 5}},
                (".financing.term_in_years", ".financing.term_in_years.invalid", "'term_in_years' describes a loan, and this block buys for cash.", None),
                id="term of a cash purchase",
            ),
            pytest.param({"escalation": {"general": True}}, (".escalation.general", ".escalation.general.invalid", "True is not a number.", None), id="boolean rate"),
            pytest.param(
                {"escalation": {"energy": {"ELECTRICITY": "x"}}},
                (".escalation.energy.ELECTRICITY", ".escalation.energy.ELECTRICITY.invalid", "'x' is not a number.", None),
                id="text for a rate",
            ),
            pytest.param(
                {"energy_prices": {"ELECTRICITY": {ParameterKeys.PRICE_WORKING: {"min": 0.2, "best": 0.3}}}},
                (
                    f".energy_prices.ELECTRICITY.{ParameterKeys.PRICE_WORKING}",
                    f".energy_prices.ELECTRICITY.{ParameterKeys.PRICE_WORKING}.invalid",
                    "{'min': 0.2, 'best': 0.3} is not a band: a band states exactly min, best and max.",
                    ParameterKeys.BAND_KEYS,
                ),
                id="band without a slot",
            ),
            pytest.param(
                {"energy_prices": {"ELECTRICITY": {ParameterKeys.PRICE_WORKING: {"min": True, "best": "x", "max": 0.4}}}},
                (
                    f".energy_prices.ELECTRICITY.{ParameterKeys.PRICE_WORKING}",
                    f".energy_prices.ELECTRICITY.{ParameterKeys.PRICE_WORKING}.invalid",
                    "min: True is not a number. best: 'x' is not a number.",
                    None,
                ),
                id="two wrong slots of a band",
            ),
            pytest.param(
                {"energy_prices": {"ELECTRICITY_FEED_IN": {}}},
                (
                    ".energy_prices.ELECTRICITY_FEED_IN",
                    ".energy_prices.ELECTRICITY_FEED_IN.missing",
                    "a carrier in energy_prices states at least one price; leave the carrier out to price it from the database.",
                    (ParameterKeys.PRICE_WORKING,),
                ),
                id="feed-in without a price",
            ),
            pytest.param(
                {"investment_overrides": 5},
                (
                    ".investment_overrides",
                    ".investment_overrides.invalid",
                    "5 is not a list of quotes; each quote is an object with stage, measure_id, amount_in_euro, source.",
                    None,
                ),
                id="quotes that are no list",
            ),
            pytest.param(
                {"investment_overrides": [_quote(), 5]},
                (".investment_overrides[1]", ".investment_overrides.invalid", "5 is not an object.", ParameterKeys.ACCEPTED_OVERRIDE),
                id="quote that is no object",
            ),
            pytest.param(
                {"investment_overrides": [{key: value for key, value in _quote().items() if key != "source"}]},
                (".investment_overrides[0].source", ".investment_overrides.source.missing", "'source' is missing.", None),
                id="quote without a source",
            ),
            pytest.param(
                {"investment_overrides": [_quote(amount_in_euro=0)]},
                (".investment_overrides[0].amount_in_euro", ".investment_overrides.amount_in_euro.invalid", "0 is not above 0.0.", None),
                id="quote of nothing",
            ),
        ],
    )
    def test_the_whole_row(self, block, row):
        """Path, code, message and accepted values."""
        assert _rows(block) == [row]

    @pytest.mark.parametrize(
        "block, path",
        [
            pytest.param({"horizon_years": None}, ".horizon_years", id="horizon"),
            pytest.param({"interest_rate": None}, ".interest_rate", id="interest"),
            pytest.param({"perspective_id": None}, ".perspective_id", id="perspective"),
            pytest.param({"subsidy_mode": None}, ".subsidy_mode", id="subsidy mode"),
            pytest.param({"financing": None}, ".financing", id="financing"),
            pytest.param({"financing": {"kind": "loan", "term_in_years": None}}, ".financing.term_in_years", id="term"),
            pytest.param({"escalation": None}, ".escalation", id="escalation"),
            pytest.param({"escalation": {"general": None}}, ".escalation.general", id="general rate"),
            pytest.param({"escalation": {"investment": None}}, ".escalation.investment", id="investment rate"),
            pytest.param({"escalation": {"feed_in": None}}, ".escalation.feed_in", id="feed-in rate"),
            pytest.param({"escalation": {"energy": {"PELLETS": None}}}, ".escalation.energy.PELLETS", id="rate of a carrier"),
            pytest.param({"energy_prices": {"PELLETS": None}}, ".energy_prices.PELLETS", id="prices of a carrier"),
            pytest.param({"energy_prices": {"PELLETS": {ParameterKeys.PRICE_WORKING: None}}}, f".energy_prices.PELLETS.{ParameterKeys.PRICE_WORKING}", id="price"),
        ],
    )
    def test_a_null_is_refused(self, block, path):
        """Leaving the key out is how a file says nothing."""
        assert _rows(block) == [(path, f"{path}.invalid", Expected.NULL, None)]

    @pytest.mark.parametrize(
        "block, message",
        [
            pytest.param("escalation.energy", "None is not an object.", id="escalation.energy"),
            pytest.param("energy_prices", "None is not an object.", id="energy_prices"),
            pytest.param(
                "investment_overrides",
                "None is not a list of quotes; each quote is an object with stage, measure_id, amount_in_euro, source.",
                id="investment_overrides",
            ),
        ],
    )
    def test_a_null_for_a_collection_is_refused(self, block, message):
        """These say what shape they expect instead of null."""
        outer, _, inner = block.partition(".")
        assert _rows({outer: {inner: None} if inner else None}) == [(f".{block}", f".{block}.invalid", message, None)]

    @pytest.mark.parametrize("number", [pytest.param(float("inf"), id="infinity"), pytest.param(10**400, id="too large")])
    @pytest.mark.parametrize(
        "block_of, path",
        [
            pytest.param(lambda number: {"interest_rate": number}, ".interest_rate", id="interest"),
            pytest.param(lambda number: {"escalation": {"general": number}}, ".escalation.general", id="rate"),
            pytest.param(lambda number: {"escalation": {"energy": {"PELLETS": number}}}, ".escalation.energy.PELLETS", id="rate of a carrier"),
            pytest.param(lambda number: {"financing": {"kind": "loan", "financed_share": number}}, ".financing.financed_share", id="financed share"),
            pytest.param(lambda number: {"financing": {"kind": "loan", "nominal_interest_rate": number}}, ".financing.nominal_interest_rate", id="loan"),
            pytest.param(lambda number: {"investment_overrides": [_quote(amount_in_euro=number)]}, ".investment_overrides.amount_in_euro", id="quote"),
        ],
    )
    def test_a_number_nothing_can_be_priced_with_is_refused(self, block_of, path, number):
        """JSON as Python reads it knows Infinity and whole numbers no float can hold."""
        ((row_path, code, message, accepted),) = _rows(block_of(number))
        assert (row_path.replace("[0]", ""), code, accepted) == (path, f"{path}.invalid", None)
        assert message == f"{number!r} is {'too large a number' if isinstance(number, int) else 'not a finite number'}."

    def test_an_integer_beyond_the_string_limit_is_refused_without_crashing(self):
        """A 5000-digit integer returns problem rows instead of ValueError from int-to-str conversion."""
        huge = 10**5000
        bits = f"an integer of {huge.bit_length()} bits"
        assert _rows({"interest_rate": huge}) == [(".interest_rate", ".interest_rate.invalid", f"{bits} is too large a number.", None)]
        assert _rows({"plan_start_year": huge}) == [
            (".plan_start_year", ".plan_start_year.invalid", f"{bits} is above the largest accepted value 2100.", None)
        ]

    @pytest.mark.parametrize("value", [pytest.param(Decimal("0.5"), id="Decimal"), pytest.param(Fraction(1, 2), id="Fraction")])
    def test_non_json_numeric_types_are_refused_consistently(self, value):
        """Decimal and Fraction are refused in scalar fields, bare bands and band slots alike."""
        assert _rows({"interest_rate": value}) == [(".interest_rate", ".interest_rate.invalid", f"{value!r} is not a number.", None)]
        assert _rows({"energy_prices": {"ELECTRICITY": {ParameterKeys.PRICE_WORKING: value}}}) == [
            (
                f".energy_prices.ELECTRICITY.{ParameterKeys.PRICE_WORKING}",
                f".energy_prices.ELECTRICITY.{ParameterKeys.PRICE_WORKING}.invalid",
                f"{value!r} is not a number or a {{min, best, max}} band.",
                None,
            )
        ]
        assert _rows({"energy_prices": {"ELECTRICITY": {ParameterKeys.PRICE_WORKING: {"min": value, "best": 0.5, "max": 0.5}}}}) == [
            (
                f".energy_prices.ELECTRICITY.{ParameterKeys.PRICE_WORKING}",
                f".energy_prices.ELECTRICITY.{ParameterKeys.PRICE_WORKING}.invalid",
                f"min: {value!r} is not a number.",
                None,
            )
        ]

    @pytest.mark.parametrize(
        "block_of, path",
        [
            pytest.param(lambda rate: {"financing": {"kind": "loan", "nominal_interest_rate": rate}}, ".financing.nominal_interest_rate", id="loan rate"),
            pytest.param(lambda rate: {"escalation": {"general": rate}}, ".escalation.general", id="general"),
            pytest.param(lambda rate: {"escalation": {"investment": rate}}, ".escalation.investment", id="investment"),
            pytest.param(lambda rate: {"escalation": {"feed_in": rate}}, ".escalation.feed_in", id="feed_in"),
            pytest.param(lambda rate: {"escalation": {"energy": {"PELLETS": rate}}}, ".escalation.energy.PELLETS", id="carrier"),
        ],
    )
    def test_a_yearly_rate_at_or_below_minus_one_is_refused(self, block_of, path):
        """Every yearly rate must be strictly above -100 %, while -99 % is accepted."""
        assert _rows(block_of(-1.0)) == [(path, f"{path}.invalid", "-1.0 is not above -1.0.", None)]
        assert not _parse(block_of(-0.99)).problems


class TestAnUnknownKey:
    """The path names the key, the code the block it stands in, and `accepted` the keys of that block."""

    @pytest.mark.parametrize("key", [pytest.param("", id="empty"), "[key]", pytest.param(0, id="number")])
    @pytest.mark.parametrize(
        "block_of, path, code, accepted",
        [
            pytest.param(lambda key: {key: 1}, "", "", ParameterKeys.ACCEPTED, id="whole block"),
            pytest.param(lambda key: {"financing": {"kind": "cash", key: 1}}, ".financing", ".financing", ParameterKeys.ACCEPTED_FINANCING, id="financing"),
            pytest.param(lambda key: {"escalation": {key: 1}}, ".escalation", ".escalation", ParameterKeys.ACCEPTED_ESCALATION, id="escalation"),
            pytest.param(lambda key: {"escalation": {"energy": {key: "x"}}}, ".escalation.energy", ".escalation.energy", Expected.CARRIERS, id="rates"),
            pytest.param(lambda key: {"energy_prices": {key: {"x": 1}}}, ".energy_prices", ".energy_prices", Expected.CARRIERS, id="prices"),
            pytest.param(
                lambda key: {"energy_prices": {"PELLETS": {ParameterKeys.PRICE_WORKING: 0.1, key: 1}}},
                ".energy_prices.PELLETS",
                ".energy_prices.PELLETS",
                ParameterKeys.ACCEPTED_ENERGY_PRICE,
                id="prices of a carrier",
            ),
            pytest.param(
                lambda key: {"investment_overrides": [_quote(**{str(key): 1})]},
                ".investment_overrides[0]",
                ".investment_overrides",
                ParameterKeys.ACCEPTED_OVERRIDE,
                id="quote",
            ),
        ],
    )
    def test_the_whole_row(self, key, block_of, path, code, accepted):
        """An empty key adds nothing to the path of its block; what stands under an unknown key is not looked at."""
        path = f"{path}.{key}" if key != "" else path
        assert _rows(block_of(key)) == [(path, f"{code}.unknown_key", f"{str(key)!r} is not an accepted key here.", accepted)]


class TestSeveralFaults:
    """Everything wrong with a file is reported in one run, each fault once."""

    def test_the_rows_follow_the_document_and_not_the_file(self):
        """Top-level keys in document order and unknown keys sorted deterministically, whatever order the file has."""
        faults = {
            "bogus": 1,
            "alpha": 2,
            "investment_overrides": 5,
            "subsidy_mode": "x",
            "plan_start_year": 26,
            "price_basis_year": 2019,
            "horizon_years": 0,
        }
        expected = [".horizon_years", ".price_basis_year", ".plan_start_year", ".subsidy_mode", ".investment_overrides", ".alpha", ".bogus"]
        assert [row[0] for row in _rows(faults)] == expected
        assert [row[0] for row in _rows(dict(reversed(faults.items())))] == expected
        nested = {"financing": {"kind": "cash", "zeta": 1, "alpha": 2}}
        nested_rev = {"financing": {"kind": "cash", "alpha": 2, "zeta": 1}}
        assert [row[0] for row in _rows(nested)] == [".financing.alpha", ".financing.zeta"]
        assert [row[0] for row in _rows(nested_rev)] == [".financing.alpha", ".financing.zeta"]

    def test_every_loan_field_of_a_cash_purchase_is_named(self):
        """One row per field, including nominal_interest_rate."""
        codes = [row[1] for row in _rows({"financing": {"kind": "cash", "financed_share": 0.5, "nominal_interest_rate": 0.03, "term_in_years": 10}})]
        assert codes == [".financing.financed_share.invalid", ".financing.nominal_interest_rate.invalid", ".financing.term_in_years.invalid"]

    @pytest.mark.parametrize("kind, fault", [pytest.param({}, "missing", id="without a kind"), pytest.param({"kind": "leasing"}, "invalid", id="with an unknown kind")])
    def test_a_loan_field_is_checked_also_when_the_kind_is_refused(self, kind, fault):
        """A correct field adds no row, a wrong one is not hidden behind the kind."""
        kind_code = f".financing.kind.{fault}"
        assert [row[1] for row in _rows({"financing": {**kind, "financed_share": 0.5, "nominal_interest_rate": 0.03}})] == [kind_code]
        assert [row[1] for row in _rows({"financing": {**kind, "financed_share": "x", "nominal_interest_rate": -1.0, "term_in_years": 0}})] == [
            kind_code,
            ".financing.financed_share.invalid",
            ".financing.nominal_interest_rate.invalid",
            ".financing.term_in_years.invalid",
        ]

    def test_the_feed_in_carrier_and_an_unknown_one_give_one_row_each(self):
        """Neither its value nor the other carrier matters."""
        rows = _rows({"escalation": {"energy": {"COAL": "bad", "ELECTRICITY_FEED_IN": -5.0, "PELLETS": 0.02}}})
        assert [row[:2] for row in rows] == [
            (".escalation.energy.ELECTRICITY_FEED_IN", ".escalation.energy.ELECTRICITY_FEED_IN.invalid"),
            (".escalation.energy.COAL", ".escalation.energy.unknown_key"),
        ]

    def test_a_second_quote_is_found_beside_an_entry_with_a_fault_of_its_own(self):
        """The refused entry 1 is no first quote; entry 2 repeats entry 0."""
        rows = _rows({"investment_overrides": [_quote(), _quote(stage=-1), _quote()]})
        assert [row[:2] for row in rows] == [
            (".investment_overrides[1].stage", ".investment_overrides.stage.invalid"),
            (".investment_overrides[2]", ".investment_overrides.duplicate"),
        ]
        assert "'pv' in stage 0 (the first is entry 0)" in rows[1][2]

    def test_a_refused_file_carries_its_problems_and_the_perspective_only(self):
        """The command still compares the perspective with its flag; nothing else of the file is used."""
        parsed = _parse({"horizon_years": 0, "perspective_id": "owner_monthly", "financing": {"kind": "loan"}, "subsidy_mode": "full", "plan_start_year": 2026})
        expected_problem = ParameterProblem(
            path="parameters.horizon_years",
            code="parameters.horizon_years.invalid",
            message="0 is below the smallest accepted value 1.",
        )
        assert parsed == StagedParameters(parameters=None, perspective_id="owner_monthly", problems=(expected_problem,))


def test_what_is_ignored_is_not_walked_through():
    """`origins` describes a run and is ignored, so its depth and size do not matter."""
    nested: Any = {}
    for _ in range(5000):
        nested = {"origins": nested}
    assert not _parse(nested).problems
