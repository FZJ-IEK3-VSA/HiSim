"""Tests for what the reader and the check of the tariff catalog refuse in a contract file or its price series.

Each refusal stops a file that would otherwise run and publish a wrong price: an amount nobody stated, a price series of
another resolution or unit, a document that is no contract.
"""

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from hisim.contracts.cost_errors import CostDataError
from hisim.economics.tariffs import contract_from_json, load_tariff_contract
from hisim.economics.validation import validate_tariff_contracts
from tests import test_economics_data_serialization as serialization

pytestmark = pytest.mark.base


def _contract_document(contract_id: str, **overrides: Any) -> Dict[str, Any]:
    """A valid flat electricity contract file with the given keys replaced."""
    # pylint: disable-next=protected-access
    return serialization.TestValidationGaps._flat_contract(contract_id, **overrides)


class TestAContractFileThatCannotBePricedIsRefused:
    """The catalog's check and its reader name the fault before a run is priced with it."""

    @pytest.mark.parametrize("prices, problems", [(["0.1"] * 35040, ["35040 spot prices"]), (["80"] * 8760, ["EUR/MWh"]), (["0.1"] * 8760, [])])
    def test_a_spot_series_no_run_could_use_is_an_error(self, tmp_path: Path, prices: List[str], problems: List[str]) -> None:
        """A quarter-hourly year and one in EUR/MWh are found in the catalog, not only when a run resolves the contract."""
        (tmp_path / "tariffs").mkdir()
        (tmp_path / "spot_series").mkdir()
        (tmp_path / "spot_series" / "custom.csv").write_text("\n".join(["price_in_euro_per_kwh", *prices]), encoding="utf-8")
        contract = _contract_document("SPOT_TEST", supply={"kind": "DYNAMIC", "spot_series": "custom"})
        (tmp_path / "tariffs" / "SPOT_TEST.json").write_text(json.dumps(contract), encoding="utf-8")
        errors = validate_tariff_contracts(str(tmp_path / "tariffs")).errors
        assert all(problem in error for problem, error in zip(problems, errors, strict=True))

    @pytest.mark.parametrize(
        "block, kind, amount",
        [
            ("supply", "FLAT", "working_price_in_euro_per_kwh"),
            ("capacity_charge", "PEAK_WINDOW", "price_in_euro_per_kw"),
            ("feed_in", "MARKET_LINKED", "rate_in_euro_per_kwh"),
            ("controllability_discount", "FIXED_ANNUAL", "annual_amount_in_euro"),
            ("controllability_discount", "GRID_FEE_SHARE", "grid_fee_reduction_share"),
        ],
    )
    def test_a_kind_without_its_amount_is_refused_and_a_stated_zero_is_not(self, block: str, kind: str, amount: str) -> None:
        """A forgotten price would charge or pay nothing without a sign of it."""
        with pytest.raises(CostDataError, match=f"{block} of kind {kind} states no {amount}"):
            contract_from_json(_contract_document("NO_AMOUNT", **{block: {"kind": kind}}))
        assert contract_from_json(_contract_document("ZERO", **{block: {"kind": kind, amount: 0.0}})).id == "ZERO"

    @staticmethod
    def _with(path: str, key: str) -> Dict[str, Any]:
        """A contract with every block, and `key` in the object at `path`."""
        band = {"name": "night", "price_in_euro_per_kwh": 0.3}
        contract = _contract_document(
            "KEYS",
            supply={"kind": "TIME_OF_USE", "bands": [band], "formula": {"spot_factor": 1.0, "markup_in_euro_per_kwh": 0.0}},
            feed_in={"kind": "NONE"}, capacity_charge={"kind": "NONE"}, controllability_discount={"kind": "NONE"},
        )
        place: Any = contract
        for part in path.split(".") if path else ():
            place = place[int(part)] if part.isdigit() else place[part]
        place[key] = "0.19"
        return contract

    @pytest.mark.parametrize(
        "path", ["", "jurisdiction", "supply", "supply.formula", "supply.bands.0", "feed_in", "capacity_charge", "controllability_discount"],
    )
    def test_a_misspelt_key_is_refused_and_a_comment_is_not(self, path: str) -> None:
        """A misspelt ``vat_rate`` would leave the price without tax."""
        assert contract_from_json(self._with(path, "comment")).id == "KEYS"
        with pytest.raises(CostDataError, match=f"tariff KEYS: {path + ': ' if path else ''}'vat_rates' is not an accepted key here."):
            contract_from_json(self._with(path, "vat_rates"))

    @pytest.mark.parametrize("key", ["id", "carrier", "jurisdiction", "valid_from_year", "supply", "standing_charge_in_euro_per_year"])
    def test_a_missing_key_is_refused(self, key: str) -> None:
        """A contract without a country would be a German one, one without a standing charge free of it."""
        contract = _contract_document("KEYS")
        del contract[key]
        with pytest.raises(CostDataError, match=f"tariff .*: '{key}' is missing."):
            contract_from_json(contract)

    def test_a_malformed_contract_file_is_a_data_error_naming_the_contract(self, tmp_path: Path) -> None:
        """A missing supply and a text that is no JSON reach the caller as the one error type of the data layer."""
        contract = _contract_document("NO_SUPPLY")
        del contract["supply"]
        (tmp_path / "NO_SUPPLY.json").write_text(json.dumps(contract), encoding="utf-8")
        (tmp_path / "NO_JSON.json").write_text("{", encoding="utf-8")
        for name in ("NO_SUPPLY", "NO_JSON"):
            with pytest.raises(CostDataError, match=name):
                load_tariff_contract(name, str(tmp_path))
