"""Whoever builds the economic parameters states each value's origin (cost provenance spec D20).

`EconomicParameters.stated_origins` and `FinancingPlan.stated_origins` carry, per field, where the builder took the
value from; the ledger records a stated field with that origin even when the value equals the engine's default. Only a
field nobody states is still told by comparing it with the default. The staged command states every assumption its
`--parameters` block sets (`StagedParameterOrigins`); a scenario that changes a field takes the field's statement away.
"""

import json

import pytest

from hisim.contracts.provenance import ParameterOrigin, StatedProvenance
from hisim.economics.calculators.financing_application import LoanTerm, LoanTermRecords
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.scenarios import apply_parameter_overrides
from hisim.economics.staged_parameter_origins import StagedParameterOrigins
from hisim.economics.staged_parameters import ParameterKeys, StagedParameters

pytestmark = pytest.mark.base


def _statement(text: str = "the plan's assumptions sheet") -> StatedProvenance:
    """A CONFIG_OVERRIDE statement with the given source text."""
    return StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text=text)


class TestTheParametersCarryTheirStatements:
    """`EconomicParameters.stated_origins`: what it may name, and how it is written and read."""

    def test_a_field_outside_the_statable_ones_is_refused(self):
        """The country is no assumption the ledger records with a value."""
        with pytest.raises(ValueError, match="stated_origins names \\['country'\\]"):
            EconomicParameters(stated_origins={"country": _statement()})

    def test_a_statement_must_be_a_stated_provenance(self):
        """A bare origin says nothing about the source."""
        with pytest.raises(ValueError, match="StatedProvenance"):
            EconomicParameters(stated_origins={"interest_rate": ParameterOrigin.CONFIG_OVERRIDE})  # type: ignore[dict-item]

    def test_the_statements_survive_a_round_trip(self):
        """`to_dict` writes them through JSON and `from_dict` reads them back."""
        parameters = EconomicParameters(interest_rate=0.03, stated_origins={"interest_rate": _statement()})
        assert EconomicParameters.from_dict(json.loads(json.dumps(parameters.to_dict()))) == parameters

    def test_a_record_without_statements_writes_no_key(self):
        """Files written before the statements existed read and write the same."""
        assert EconomicParameters.STATED_ORIGINS_KEY not in EconomicParameters().to_dict()


class TestTheStatementWinsOverTheComparison:
    """`EngineDefaults.record_for` and `caller_record`."""

    def test_a_stated_value_at_the_default_is_the_statement_not_the_default(self):
        """The interest rate the block writes as 0.03 is the block's, though the engine's default is 0.03 too."""
        record = EngineDefaults.record_for(EconomicParameters(stated_origins={"interest_rate": _statement()}), EngineParameter.INTEREST_RATE)
        assert (record.origin, record.source_text, record.value, record.unit, record.detail) == (
            ParameterOrigin.CONFIG_OVERRIDE,
            "the plan's assumptions sheet",
            0.03,
            "1/a",
            None,
        )

    def test_a_stated_value_off_the_default_names_the_default_it_replaces(self):
        """The statement's source, and the detail the comparison would have given."""
        parameters = EconomicParameters(interest_rate=0.05, stated_origins={"interest_rate": _statement()})
        record = EngineDefaults.record_for(parameters, EngineParameter.INTEREST_RATE)
        assert (record.source_text, record.detail) == ("the plan's assumptions sheet", "replaces the engine default 0.03")

    def test_an_unstated_value_at_the_default_is_still_the_engine_default(self):
        """Nobody stated anything, so the comparison decides (the only place it still does)."""
        record = EngineDefaults.record_for(EconomicParameters(), EngineParameter.INTEREST_RATE)
        assert record.origin is ParameterOrigin.ENGINE_DEFAULT

    def test_a_value_without_a_default_carries_the_statement(self):
        """A spread rate the block sets is the block's."""
        parameters = EconomicParameters(spread_escalation_rate=0.01, stated_origins={"spread_escalation_rate": _statement()})
        record = EngineDefaults.caller_record(parameters, "spread_escalation_rate", "parameters.spread_escalation_rate", 0.01, "1/a", None)
        assert (record.origin, record.source_text, record.unit) == (ParameterOrigin.CONFIG_OVERRIDE, "the plan's assumptions sheet", "1/a")

    def test_a_value_without_a_default_and_without_a_statement_is_the_callers_configuration(self):
        """The record `configured_record` gives, with its stated source text."""
        record = EngineDefaults.caller_record(EconomicParameters(), "spread_escalation_rate", "parameters.spread_escalation_rate", 0.01, "1/a", "d")
        assert record == EngineDefaults.configured_record("parameters.spread_escalation_rate", 0.01, "1/a", "d")


class TestALoanCarriesItsStatements:
    """`FinancingPlan.stated_origins` and `LoanTermRecords.plan_record`."""

    def test_a_stated_term_at_the_default_is_the_statement(self):
        """A financed share of 1.0 the block writes is the block's, not the engine's default."""
        plan = FinancingPlan(financed_share=1.0, stated_origins={"financed_share": _statement()})
        record = LoanTermRecords.plan_record(plan, LoanTerm.FINANCED_SHARE)
        assert (record.origin, record.source_text, record.unit) == (ParameterOrigin.CONFIG_OVERRIDE, "the plan's assumptions sheet", "1")

    def test_an_unstated_term_at_the_default_is_the_engine_default(self):
        """The comparison still decides for a plan from a perspective file or code."""
        assert LoanTermRecords.plan_record(FinancingPlan(), LoanTerm.FINANCED_SHARE).origin is ParameterOrigin.ENGINE_DEFAULT

    def test_a_term_outside_the_statable_ones_is_refused(self):
        """The scheme that subsidizes a loan is no term the ledger records with a value."""
        with pytest.raises(ValueError, match="subsidized_by_scheme_id"):
            FinancingPlan(stated_origins={"subsidized_by_scheme_id": _statement()})


class TestTheStagedBlockStatesWhatItSets:
    """`StagedParameterOrigins.statements` and `applied`."""

    def test_statements_name_every_key_the_block_sets_and_skip_null(self):
        """A nested key is found under its parent; a null or missing key states nothing."""
        raw = {"interest_rate": 0.03, "escalation": {"general": None, "investment": 0.02}}
        stated = StagedParameterOrigins.statements(raw, ParameterKeys.ENGINE_FIELDS)
        assert stated == {
            "interest_rate": _statement("the staged command's --parameters block (parameters.interest_rate)"),
            "investment_price_escalation_rate": _statement("the staged command's --parameters block (parameters.escalation.investment)"),
        }

    def test_statements_of_a_parent_that_is_no_mapping_are_none(self):
        """A key under a value that is not a block cannot be set by it."""
        assert not StagedParameterOrigins.statements({"financing": "cash"}, StagedParameterOrigins.LOAN_FIELDS)

    def test_applied_states_the_parameters_and_the_loan_terms_the_block_sets(self):
        """The horizon and the loan's rate are the block's; the stored interest rate keeps its statement."""
        stored = EconomicParameters(country="DE", price_basis_year=2026, stated_origins={"interest_rate": _statement("stage file")})
        raw = {"horizon_years": 20, "financing": {"kind": "loan", "nominal_interest_rate": 0.04}}
        parsed = StagedParameterOrigins.applied(StagedParameters.from_mapping(raw, stored), raw)
        assert parsed.parameters is not None and parsed.financing is not None
        assert parsed.parameters.stated_origins == {
            "interest_rate": _statement("stage file"),
            "observation_period_in_years": _statement("the staged command's --parameters block (parameters.horizon_years)"),
        }
        assert parsed.financing.stated_origins == {
            "nominal_interest_rate": _statement("the staged command's --parameters block (parameters.financing.nominal_interest_rate)"),
        }

    def test_applied_leaves_a_refused_block_alone(self):
        """A block with problems has no parameters to state anything on."""
        raw = {"horizon_years": "twenty"}
        parsed = StagedParameters.from_mapping(raw, EconomicParameters(country="DE"))
        assert parsed.parameters is None
        assert StagedParameterOrigins.applied(parsed, raw) is parsed


class TestAScenarioTakesTheStatementAway:
    """`apply_parameter_overrides`: the value is the scenario's now, so the builder's statement no longer holds."""

    def test_an_overridden_field_loses_its_statement_and_the_others_keep_theirs(self):
        """Both a plain and a dotted override clear the field they change."""
        stated = {name: _statement() for name in ("interest_rate", "energy_price_escalation_rates", "observation_period_in_years")}
        base = EconomicParameters(stated_origins=stated)
        changed = apply_parameter_overrides(base, {"interest_rate": 0.05, "energy_price_escalation_rates.ELECTRICITY": 0.04})
        assert changed.stated_origins == {"observation_period_in_years": _statement()}
        assert len(base.stated_origins) == 3
