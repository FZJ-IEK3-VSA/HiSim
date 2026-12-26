"""Every number in the ledger states its unit, and a categorical value states none.

`ProvenanceLedger.record` refuses a numeric record (a number or a band) without a unit and a categorical one (a text,
a yes or no) with a unit, so a reader of `cost_provenance.json` never has to guess whether 0.3 is a share, a rate or
euro. The producers state the unit beside the value: an override by its field (`ComponentCostFacts.OVERRIDE_UNITS`),
an annualized energy in kWh/a, a calendar year as `ParameterProvenance.CALENDAR_YEAR_UNIT`, a subsidy answer or fact
by its field (`SubsidyInputRecords.UNITS`, `FACT_UNITS`).
"""

import json
from typing import Any, Iterator, Tuple

import pytest

from hisim.economics.calculators.subsidy_inputs import SubsidyInputRecords
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.subsidies import SubsidyCatalog
from hisim.contracts.uncertainty import UncertainValue
from tests.test_economics_report_goldens import PARAMETERS, PERSPECTIVES, make_inputs

pytestmark = pytest.mark.base


def _record(value: Any, unit: Any) -> ParameterProvenance:
    """A REQUEST record of the given value and unit."""
    return ParameterProvenance(parameter="HP.x", value=value, origin=ParameterOrigin.REQUEST, source_text="the request", unit=unit)


class TestIsNumeric:
    """`ParameterProvenance.is_numeric`: a number or a band, never a yes or no."""

    @pytest.mark.parametrize("value", [9.0, 9, UncertainValue.exact(1.0)])
    def test_numbers_and_bands_are_numeric(self, value):
        """A float, an int and a band need a unit."""
        assert _record(value, "kW").is_numeric

    @pytest.mark.parametrize("value", ["ANNUITY", True, "true"])
    def test_texts_and_truth_values_are_categorical(self, value):
        """A bool is an int in Python, but a yes or no has no unit."""
        assert not _record(value, None).is_numeric


class TestTheLedgerRefusesAMissingOrAStrayUnit:
    """`ProvenanceLedger.record`."""

    def test_a_number_with_its_unit_is_recorded(self):
        """The usual case."""
        assert ProvenanceLedger().record(_record(9.0, "kW")) == 0

    def test_a_number_without_a_unit_is_refused(self):
        """0.3 could be a share, a rate or euro."""
        with pytest.raises(ValueError, match="every number states its unit"):
            ProvenanceLedger().record(_record(0.3, None))

    def test_a_category_with_a_unit_is_refused(self):
        """A payout kind has no unit."""
        with pytest.raises(ValueError, match="a categorical value states none"):
            ProvenanceLedger().record(_record("UPFRONT_GRANT", "EUR"))


class TestTheProducersStateTheirUnits:
    """The tables the producers read the units from, and an evaluated ledger."""

    def test_every_override_field_has_a_unit(self):
        """`ComponentCostFacts.OVERRIDE_UNITS` covers every field that names an override."""
        overrides = {name for name in ComponentCostFacts.__dataclass_fields__ if "_override" in name}
        assert overrides == set(ComponentCostFacts.OVERRIDE_UNITS)

    def test_an_override_record_carries_its_unit(self):
        """A stated lifetime is in years."""
        record = ParameterProvenance.of_override("HP", "lifetime_override_in_years", 18.0, "offer", ComponentCostFacts.OVERRIDE_UNITS["lifetime_override_in_years"])
        assert record.unit == "a"

    @staticmethod
    def _measure_fields(node: Any) -> Iterator[Tuple[str, Any]]:
        """Yield (field, value) of every condition leaf below a catalog node that reads a measure's technical attribute."""
        if isinstance(node, dict):
            field_name = node.get("field")
            if isinstance(field_name, str) and field_name.startswith("measure.technical_attributes."):
                yield field_name[len("measure."):], node.get("value")
            for child in node.values():
                yield from TestTheProducersStateTheirUnits._measure_fields(child)
        elif isinstance(node, list):
            for child in node:
                yield from TestTheProducersStateTheirUnits._measure_fields(child)

    @pytest.mark.parametrize("country", ["AT", "DE", "IE"])
    def test_every_numeric_attribute_a_shipped_condition_reads_has_a_unit(self, country):
        """A numeric attribute missing from `FACT_UNITS` would make the ledger refuse the evaluation."""
        catalog_file = SubsidyCatalog.shipped_catalog_file(country)
        assert catalog_file is not None
        with open(catalog_file, encoding="utf-8") as handle:
            raw = json.load(handle)
        for field_path, value in self._measure_fields(raw):
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                assert field_path in SubsidyInputRecords.FACT_UNITS, field_path

    def test_every_record_of_an_evaluation_states_a_unit_exactly_when_numeric(self):
        """End to end on the report fixture with subsidies, a loan and an existing register."""
        result = EconomicEvaluator(CostDatabase(), PARAMETERS).evaluate(make_inputs(), PERSPECTIVES[2])
        assert result.ledger is not None
        units = {record.parameter: record.unit for record in result.ledger.records}
        assert units["simulation.ELECTRICITY.energy_bought"] == "kWh/a"
        assert units["existing_assets.GAS_HEATER.installation_year"] == ParameterProvenance.CALENDAR_YEAR_UNIT
        assert units["HeatPump.lifetime_override_in_years"] == "a"
        assert all(record.is_numeric == bool(record.unit) for record in result.ledger.records)
