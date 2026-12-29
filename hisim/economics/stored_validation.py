"""Validation helpers for stored lifecycle-cost JSON and CSV files.

Keeps JSON type checks and CSV row parsing out of `serialization.py` so every damaged field names its key or line and
turns into a `CostDataError`.
"""

from __future__ import annotations

import csv
import json
import math
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.result_records import LifecycleCo2Result, ResultRecordCodecs
from hisim.economics.timeline import Actor, CashFlowEntry, CostCategory, SubjectKind, discount_factor


@contextmanager
def refusing_damage(source: str) -> Iterator[None]:
    """Turn what a missing key, wrong type or syntax fault raises while `source` is read into `CostDataError`.

    Example: a perspective without its heat subjects ends with ``"lifecycle_costs.json, perspective 'gross' is damaged
    (KeyError: 'heat_subjects'). Run the economic evaluation again."``.

    Args:
        source: The file and the place in it, for the message.

    Raises:
        CostDataError: For every structural, numeric, decoding, CSV or I/O error in the block; `CostDataError` passes
            unchanged.
    """
    try:
        yield
    except CostDataError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, UnicodeDecodeError, csv.Error, OSError) as error:
        raise CostDataError(
            f"{source} is damaged ({type(error).__name__}: {error}). Run the economic evaluation again."
        ) from error


def read_json_checked(path: str) -> Any:
    """Read and parse a JSON file, turning syntactic or encoding damage into `CostDataError`."""
    with refusing_damage(path):
        with open(path, encoding="utf-8") as file:
            return json.load(file)


def require_mapping(value: Any, key: str) -> Mapping[str, Any]:
    """Require a JSON object for `key`."""
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be an object, got {type(value).__name__}")
    return value


def require_number(value: Any, key: str) -> float:
    """Require a finite JSON number (never a boolean or float-overflowing int) for `key`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a finite number, got {value!r}")
    try:
        numeric = float(value)
    except OverflowError as error:
        raise ValueError(f"{key} must be a finite number, got {value!r}") from error
    if not math.isfinite(numeric):
        raise ValueError(f"{key} must be a finite number, got {value!r}")
    return numeric


def require_number_map(value: Any, key: str) -> Dict[str, float]:
    """Require a JSON object mapping strings to finite numbers for `key`."""
    return {str(k): require_number(v, f"{key}.{k}") for k, v in require_mapping(value, key).items()}


def require_int_list(value: Any, key: str) -> List[int]:
    """Require a JSON list of integers (never booleans) for `key`."""
    if not isinstance(value, list) or any(isinstance(item, bool) or not isinstance(item, int) for item in value):
        raise ValueError(f"{key} must be a list of integers, got {value!r}")
    return list(value)


def parse_lifecycle_co2(raw_co2: Any) -> LifecycleCo2Result:
    """Validate and rebuild a stored `LifecycleCo2Result` from its JSON block, naming any damaged key."""
    co2 = require_mapping(raw_co2, "lifecycle_co2")
    op_by_year = co2["operational_co2_by_year_in_kg"]
    if not isinstance(op_by_year, list):
        raise ValueError(f"lifecycle_co2.operational_co2_by_year_in_kg must be a list, got {type(op_by_year).__name__}")
    ef_key = "lifecycle_co2.emission_factor_by_carrier_in_kg_per_kwh"
    basis_key = "lifecycle_co2.embodied_basis_by_subject"
    emb_ids_key = "lifecycle_co2.embodied_provenance_ids_by_subject"
    op_ids_key = "lifecycle_co2.operational_provenance_ids_by_carrier"
    return LifecycleCo2Result(
        embodied_co2_in_kg=require_number(co2["embodied_co2_in_kg"], "lifecycle_co2.embodied_co2_in_kg"),
        operational_co2_by_year_in_kg=[
            require_number(v, f"lifecycle_co2.operational_co2_by_year_in_kg[{i}]") for i, v in enumerate(op_by_year)
        ],
        operational_co2_by_carrier_in_kg=require_number_map(
            co2["operational_co2_by_carrier_in_kg"], "lifecycle_co2.operational_co2_by_carrier_in_kg"
        ),
        total_co2_in_kg=require_number(co2["total_co2_in_kg"], "lifecycle_co2.total_co2_in_kg"),
        embodied_by_subject_in_kg=require_number_map(
            co2["embodied_by_subject_in_kg"], "lifecycle_co2.embodied_by_subject_in_kg"
        ),
        emission_factor_by_carrier_in_kg_per_kwh=require_number_map(
            co2.get("emission_factor_by_carrier_in_kg_per_kwh", {}), ef_key
        ),
        embodied_basis_by_subject={
            subject: ResultRecordCodecs.EMBODIED_CO2_BASIS.from_json(dict(require_mapping(value, f"{basis_key}.{subject}")))
            for subject, value in require_mapping(co2.get("embodied_basis_by_subject", {}), basis_key).items()
        },
        embodied_provenance_ids_by_subject={
            subject: require_int_list(ids, f"{emb_ids_key}.{subject}")
            for subject, ids in require_mapping(co2.get("embodied_provenance_ids_by_subject", {}), emb_ids_key).items()
        },
        operational_provenance_ids_by_carrier={
            carrier: require_int_list(ids, f"{op_ids_key}.{carrier}")
            for carrier, ids in require_mapping(co2.get("operational_provenance_ids_by_carrier", {}), op_ids_key).items()
        },
    )


def entry_from_csv_row(row: Mapping[Any, Any]) -> Tuple[CashFlowEntry, UncertainValue]:
    """Return the cash flow and stored discounted band of one row of ``cash_flow_timeline.csv``.

    Args:
        row: Cells by column name, as `csv.DictReader` yields them.

    Raises:
        ValueError: If a cell is missing, extra, non-numeric, or outside its domain.
    """
    if None in row or None in row.values():
        raise ValueError("the row has another number of cells than the header")
    if int(row["entry_id"]) < 0:
        raise ValueError(f"entry_id must be non-negative, got {row['entry_id']!r}")
    discounted = UncertainValue(
        best_estimate=float(row["discounted_best_estimate"]),
        minimum=float(row["discounted_min"]),
        maximum=float(row["discounted_max"]),
    )
    entry = CashFlowEntry(
        year=int(row["year"]),
        amount_in_euro=UncertainValue(
            best_estimate=float(row["nominal_best_estimate"]),
            minimum=float(row["nominal_min"]),
            maximum=float(row["nominal_max"]),
        ),
        category=CostCategory(row["category"]),
        subject=row["subject"],
        subject_kind=SubjectKind(row["subject_kind"]),
        payer=Actor(row["payer"]),
        subsidy_scheme_id=row["subsidy_scheme_id"] or None,
        provenance_ids=tuple(int(part) for part in row["provenance_ids"].split()),
        heat_cost_share=float(row["heat_cost_share"]) if row["heat_cost_share"] else None,
    )
    return entry, discounted


def verify_discounted_rows(
    entries: Sequence[CashFlowEntry],
    stored_rows: Sequence[Tuple[int, UncertainValue]],
    interest_rate: float,
    csv_path: str,
    json_name: str,
    first_difference: Callable[[Any, Any, str], Optional[str]],
) -> None:
    """Verify every stored CSV discounted band agrees with its nominal entry at `interest_rate`."""
    for entry, (line_num, stored_disc) in zip(entries, stored_rows, strict=True):
        expected_disc = entry.amount_in_euro.scale(discount_factor(interest_rate, entry.year))
        for col, stored_val, expected_val in (
            ("discounted_min", stored_disc.minimum, expected_disc.minimum),
            ("discounted_best_estimate", stored_disc.best_estimate, expected_disc.best_estimate),
            ("discounted_max", stored_disc.maximum, expected_disc.maximum),
        ):
            diff = first_difference(stored_val, expected_val, col)
            if diff is not None:
                raise CostDataError(
                    f"{csv_path}, line {line_num} does not match {json_name} ({diff}). Run the economic evaluation again."
                )
