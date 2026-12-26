"""A staged plan's value read from a calculation request names the stage whose request it is.

Each stage of a staged plan is translated from a calculation request of its own, so a request pointer alone does not
say which request to resolve it in: ``/package/measures/0/cost`` is a different band in two stages. The owner decided
on 2026-12-21 that such an input names its stage. The staged evaluator prices each stage inside
`ProvenanceLedger.recording_stage`, which stamps the stage's index on every record with a pointer
(`ParameterProvenance.request_stage`), and `cost_provenance.json` writes it. These tests hold the check, the scope and
the serialization; tests/renovisor/test_staged_economics.py resolves every pointer of a real plan in its stage's
request.
"""

import pytest

from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.provenance import ProvenanceLedger

pytestmark = pytest.mark.base


class Values:
    """The records the tests use."""

    POINTER = "/package/measures/0/cost"

    @classmethod
    def pointed(cls, stage=None) -> ParameterProvenance:
        """A REQUEST price band read from one request field, optionally with its stage."""
        return ParameterProvenance(
            parameter="external_insulation.investment_cost_override_in_euro",
            value=12000.0,
            origin=ParameterOrigin.REQUEST,
            unit="EUR",
            source_text="materials.yaml measure_costs",
            request_pointer=cls.POINTER,
            request_stage=stage,
        )

    @staticmethod
    def unpointed() -> ParameterProvenance:
        """A value the setup states, with no request field behind it."""
        return ParameterProvenance(
            parameter="parameters.interest_rate", value=0.03, origin=ParameterOrigin.CONFIG_OVERRIDE, unit="1/a", source_text="the plan's block"
        )


class TestRequestStageProblem:
    """`ParameterProvenance.request_stage_problem`, called directly."""

    @pytest.mark.parametrize("stage", [0, 1, 7])
    def test_a_stage_beside_a_pointer_is_fine(self, stage):
        """Any index from 0 may stand beside a pointer."""
        assert ParameterProvenance.request_stage_problem(stage, Values.POINTER) is None

    def test_no_stage_is_fine_with_or_without_a_pointer(self):
        """A calculation priced alone has one request and names no stage."""
        assert ParameterProvenance.request_stage_problem(None, Values.POINTER) is None
        assert ParameterProvenance.request_stage_problem(None, None) is None

    def test_a_stage_without_a_pointer_is_named(self):
        """A stage names the request of a pointer; without one it names nothing."""
        assert "only beside a request pointer" in str(ParameterProvenance.request_stage_problem(1, None))

    @pytest.mark.parametrize("stage", [-1, True, 1.0, "1"])
    def test_something_else_than_an_index_is_named(self, stage):
        """A negative number, a bool, a float or a text is no stage index."""
        assert "no stage index" in str(ParameterProvenance.request_stage_problem(stage, Values.POINTER))


class TestTheRecord:
    """The record and its place in `cost_provenance.json`."""

    def test_the_stage_is_written_after_the_pointer_and_read_back(self):
        """`to_json` writes the stage right after the pointer; `from_json` reads the record back equal."""
        written = Values.pointed(1).to_json()
        keys = list(written)
        assert keys[keys.index("request_pointer") + 1] == "request_stage" and written["request_stage"] == 1
        assert ParameterProvenance.from_json(written) == Values.pointed(1)

    def test_an_archived_record_without_the_key_reads_as_none(self):
        """A ledger written before the stage was recorded loads with none."""
        written = Values.pointed(1).to_json()
        del written["request_stage"]
        assert ParameterProvenance.from_json(written).request_stage is None

    def test_the_ledger_refuses_a_stage_without_a_pointer(self):
        """The ledger names the record and the problem."""
        record = ParameterProvenance(
            parameter="parameters.interest_rate", value=0.03, origin=ParameterOrigin.CONFIG_OVERRIDE, unit="1/a", source_text="x", request_stage=1
        )
        with pytest.raises(ValueError, match="parameters.interest_rate"):
            ProvenanceLedger().record(record)


class TestRecordingAStage:
    """`ProvenanceLedger.recording_stage`: the scope the staged evaluator prices each stage in."""

    def test_a_pointed_record_gets_the_stage_and_an_unpointed_one_does_not(self):
        """Inside the scope the band is stage 1's; the interest rate points nowhere and stays without a stage."""
        ledger = ProvenanceLedger()
        with ledger.recording_stage(1):
            band = ledger.record(Values.pointed())
            rate = ledger.record(Values.unpointed())
        assert ledger.get(band).request_stage == 1
        assert ledger.get(rate).request_stage is None

    def test_the_same_field_of_two_stages_is_two_records(self):
        """The same pointer and value read in two stages intern apart, so each resolves in its own request."""
        ledger = ProvenanceLedger()
        with ledger.recording_stage(0):
            first = ledger.record(Values.pointed())
        with ledger.recording_stage(1):
            second = ledger.record(Values.pointed())
            again = ledger.record(Values.pointed())
        assert first != second and second == again
        assert [record.request_stage for record in ledger.records] == [0, 1]

    def test_outside_a_scope_nothing_is_stamped(self):
        """A calculation priced alone records its pointers without a stage."""
        ledger = ProvenanceLedger()
        assert ledger.get(ledger.record(Values.pointed())).request_stage is None

    def test_a_record_that_states_its_stage_keeps_it(self):
        """The scope fills a missing stage; it does not overwrite one."""
        ledger = ProvenanceLedger()
        with ledger.recording_stage(1):
            record_id = ledger.record(Values.pointed(0))
        assert ledger.get(record_id).request_stage == 0

    def test_the_scope_ends_with_the_block_also_when_it_raises(self):
        """An error inside a stage does not leave the ledger recording that stage."""
        ledger = ProvenanceLedger()
        with pytest.raises(RuntimeError):
            with ledger.recording_stage(1):
                raise RuntimeError("the stage failed")
        assert ledger.get(ledger.record(Values.pointed())).request_stage is None

    def test_stages_do_not_nest_and_an_index_is_checked(self):
        """A second stage inside the first, or a negative index, is refused."""
        ledger = ProvenanceLedger()
        with ledger.recording_stage(0):
            with pytest.raises(ValueError, match="already"):
                with ledger.recording_stage(1):
                    pass
        with pytest.raises(ValueError, match="no stage index"):
            with ledger.recording_stage(-1):
                pass
