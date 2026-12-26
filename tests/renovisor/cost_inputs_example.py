"""The excerpt of a priced plan that the interface bundle's ``cost-inputs.example.json`` holds.

The example shows the three input sections of both documents on a real calculation: a few figures of the mockup
plan's ``economics_result.json`` with every input and source they cite, and the package's ``result.json`` with three
of its KPI leaves and its sections in full. `CostInputsExample.excerpt` cuts that excerpt out of the documents a run
writes, so ``tests/renovisor/test_staged_economics.py`` can hold the committed example to the run, and
``tests/renovisor/test_cost_inputs_bundle.py`` tests the cutting on small documents.
"""

import math
from typing import Any, ClassVar, Dict, List, Tuple


class CostInputsExample:
    """Cuts the example out of one plan's ``economics_result.json`` and one ``result.json``, and compares two examples."""

    #: The file name each excerpt is keyed by in the example.
    ECONOMICS_KEY: ClassVar[str] = "economics_result.json"
    RESULT_KEY: ClassVar[str] = "result.json"
    #: The three keys of both documents.
    SECTION_KEYS: ClassVar[Tuple[str, ...]] = ("input_values", "input_sources", "value_inputs")
    #: The plan's ``by_subject`` rows the example shows, by subject, with the column of each: a priced device, an
    #: envelope measure with request inputs of its stage, a reader's quote, and a kept element that books nothing.
    SUBJECT_COLUMNS: ClassVar[Tuple[Tuple[str, str], ...]] = (
        ("pv-azimuth_180_tilt_30-PVSystem", "investment_in_euro"),
        ("external_insulation", "investment_in_euro"),
        ("hot_water_tank_and_pipe_insulation", "investment_in_euro"),
        ("envelope_floor", "npv_in_euro"),
    )
    #: The scheme whose first ``subsidies`` row of the plan the example shows.
    SCHEME: ClassVar[str] = "IE_SEAI_SOLAR_PV"
    #: The other figures and rows the example shows, by pointer.
    POINTERS: ClassVar[Tuple[str, ...]] = (
        "/plan/totals/sunk_cost_written_off_in_euro",
        "/plan/energy_year1/0",
        "/plan/co2/operational_year1_in_kg",
        "/plan/co2/by_year_in_kg/0",
        "/plan/co2/by_year_in_kg/12",
        "/reference/annual/0",
    )
    #: The KPI leaves of ``result.json`` the example shows: one PARTIAL for a short run only, one for a short run and an
    #: unreviewed input, and one SIMULATED.
    KPIS: ClassVar[Tuple[str, ...]] = ("energy_demand_in_kilowatt_hour_per_year", "emissions_in_kg_co2_per_year", "embodied_co2_in_kg")
    #: How far a number of a fresh run may lie from the example's, relative to it: a simulated quantity differs by
    #: floating-point and weather-cache noise between machines.
    RELATIVE_TOLERANCE: ClassVar[float] = 1e-3

    @classmethod
    def excerpt(cls, economics: Dict[str, Any], result: Dict[str, Any]) -> Dict[str, Any]:
        """Return the example: the chosen figures of ``economics_result.json`` with their inputs, and ``result.json``.

        Args:
            economics: A plan's ``economics_result.json`` (schema 14).
            result: A package's ``result.json`` (schema 1).

        Raises:
            KeyError: If a chosen row, scheme, figure or KPI is not in the documents.
        """
        return {
            cls.ECONOMICS_KEY: cls.sections_of(economics, cls.pointers(economics)),
            cls.RESULT_KEY: {
                "schema_version": result["schema_version"],
                "kpis": {field: result["kpis"][field] for field in cls.KPIS},
                **{key: result[key] for key in cls.SECTION_KEYS},
            },
        }

    @classmethod
    def pointers(cls, economics: Dict[str, Any]) -> List[str]:
        """Return the pointers the example shows: the chosen subject columns and scheme row of the plan, then `POINTERS`.

        Example: with ``pv-azimuth_180_tilt_30-PVSystem`` the nineteenth row of the plan's ``by_subject``, the first pointer is
        ``/plan/by_subject/18/investment_in_euro``.

        Raises:
            KeyError: If a chosen subject or the scheme has no row in the plan.
        """
        rows = {row["subject"]: index for index, row in reversed(list(enumerate(economics["plan"]["by_subject"])))}
        schemes = {row["scheme"]: index for index, row in reversed(list(enumerate(economics["plan"]["subsidies"])))}
        subject_pointers = [f"/plan/by_subject/{rows[subject]}/{column}" for subject, column in cls.SUBJECT_COLUMNS]
        return [*subject_pointers, f"/plan/subsidies/{schemes[cls.SCHEME]}", *cls.POINTERS]

    @classmethod
    def sections_of(cls, document: Dict[str, Any], pointers: List[str]) -> Dict[str, Any]:
        """Return the three sections cut down to the given pointers, the inputs they cite and the sources those cite.

        Example: pointers ``["/a"]`` with ``value_inputs`` ``{"/a": [3], "/b": [4]}`` keep input 3 and its sources only.

        Raises:
            KeyError: If a pointer has no list in the document.
        """
        value_inputs = {pointer: document["value_inputs"][pointer] for pointer in pointers}
        cited = {record_id for ids in value_inputs.values() for record_id in ids}
        input_values = [entry for entry in document["input_values"] if entry["id"] in cited]
        source_ids = {source_id.split("#")[0] for entry in input_values for source_id in entry["source_ids"]}
        input_sources = [source for source in document["input_sources"] if source["id"] in source_ids]
        return {"input_values": input_values, "input_sources": input_sources, "value_inputs": value_inputs}

    @classmethod
    def close(cls, expected: Any, actual: Any) -> bool:
        """Return whether two JSON values are equal, decimal numbers within `RELATIVE_TOLERANCE` of each other.

        Example: ``close({"a": [1.0, "x"]}, {"a": [1.0004, "x"]})`` is True; a key, an order or a string that differs
        makes it False. Integers (ids, years) and booleans are compared exactly.
        """
        if isinstance(expected, bool) or isinstance(actual, bool):
            return expected is actual
        if isinstance(expected, int) and isinstance(actual, int):
            return expected == actual
        if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
            return math.isclose(expected, actual, rel_tol=cls.RELATIVE_TOLERANCE)
        if isinstance(expected, dict) and isinstance(actual, dict):
            return list(expected) == list(actual) and all(cls.close(expected[key], actual[key]) for key in expected)
        if isinstance(expected, list) and isinstance(actual, list):
            return len(expected) == len(actual) and all(cls.close(one, other) for one, other in zip(expected, actual, strict=True))
        return bool(expected == actual)
