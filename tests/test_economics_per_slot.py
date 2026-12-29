"""The generic per-slot record and the scan that keeps string-keyed slot dicts out of the engine."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar, List

import pytest

from hisim.contracts.uncertainty import PerSlot, Slot, UncertainValue
from hisim.economics import views
from hisim.economics.reporting.charts import _payback_svg
from hisim.economics.reporting.sections_charts import _levy_world_verdicts, _savings_curve
from hisim.economics.results import VariantComparison
from hisim.economics.subsidies import PayoutKind, SubsidyAward, SubsidyDecision
from hisim.economics.subsidies.assessment import SubsidyCodecs

pytestmark = pytest.mark.base


class TestPerSlot:
    """The three coherent worlds as one typed record, with the operations the engine reads it through."""

    def test_map_and_zip_apply_slot_by_slot_in_order(self):
        """Mapping and zipping touch the three worlds independently and keep their order."""
        slots = PerSlot(low=1, best_estimate=2, high=3)
        assert slots.map(lambda value: value * 10) == PerSlot(low=10, best_estimate=20, high=30)
        assert slots.zip(PerSlot(low=4, best_estimate=5, high=6), lambda a, b: a + b) == PerSlot(
            low=5, best_estimate=7, high=9
        )
        assert slots.zip(PerSlot(low=4, best_estimate=5, high=6)) == PerSlot(
            low=(1, 4), best_estimate=(2, 5), high=(3, 6)
        )

    def test_negated_and_envelope_order_the_outer_slots_around_the_best_estimate(self):
        """Negation preserves slot order; the envelope sorts the outer slots around the best estimate."""
        slots = PerSlot(low=-100.0, best_estimate=250.0, high=700.0)
        assert slots.negated() == PerSlot(low=100.0, best_estimate=-250.0, high=-700.0)
        assert slots.negated().envelope() == UncertainValue(
            best_estimate=-250.0, minimum=-700.0, maximum=100.0
        )
        assert PerSlot(low=3.0, best_estimate=1.0, high=2.0).envelope() == UncertainValue(
            best_estimate=1.0, minimum=1.0, maximum=3.0
        )

    def test_band_conversion_round_trips_through_per_slot(self):
        """An ordered band converts to a per-slot record and back unchanged."""
        band = UncertainValue(best_estimate=2.0, minimum=1.0, maximum=3.0)
        assert band.per_slot() == PerSlot(low=1.0, best_estimate=2.0, high=3.0)
        assert PerSlot.from_uncertain(band) == band.per_slot()
        assert band.per_slot().to_band() == {"min": 1.0, "best": 2.0, "max": 3.0}
        assert band.per_slot().envelope() == band

    def test_stored_spelling_preserves_key_order_and_round_trips(self):
        """The stored mapping uses the slot spelling in LOW, BEST_ESTIMATE, HIGH order."""
        slots = PerSlot(low=1, best_estimate=2, high=3)
        stored = slots.to_stored()
        assert list(stored) == ["low", "best_estimate", "high"]
        assert stored == {"low": 1, "best_estimate": 2, "high": 3}
        assert PerSlot.from_stored(stored) == slots
        assert PerSlot.from_stored({Slot.LOW: 1, Slot.BEST_ESTIMATE: 2, Slot.HIGH: 3}) == slots

    def test_stored_spelling_can_omit_absent_or_excluded_slots(self):
        """Optional and legacy stored fields can omit absent or specific slots."""
        optional = PerSlot(low=None, best_estimate="answer", high=None)
        assert optional.to_stored(omit_none=True) == {"best_estimate": "answer"}
        assert optional.to_stored() == {"low": None, "best_estimate": "answer", "high": None}
        assert optional.to_stored(exclude=(Slot.BEST_ESTIMATE,)) == {"low": None, "high": None}
        assert PerSlot.from_stored({"low": 1}, default=None) == PerSlot(low=1, best_estimate=None, high=None)

    def test_stored_parser_refuses_unknown_duplicate_and_missing_slots(self):
        """An unknown, duplicate or missing slot is refused rather than silently defaulted."""
        class DuplicateKeys:
            """A malformed mapping that yields one slot key twice."""

            def items(self):
                """Return two entries for the LOW slot."""
                return [(Slot.LOW, 1), ("low", 2), ("best_estimate", 3), ("high", 4)]

        with pytest.raises(ValueError, match="keyed by evaluation slot"):
            PerSlot.from_stored({"average": 1}, context="example.field")
        with pytest.raises(ValueError, match="more than once"):
            PerSlot.from_stored(DuplicateKeys(), context="example.field")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="high"):
            PerSlot.from_stored({"low": 1, "best_estimate": 2}, context="example.field")

    def test_iteration_and_indexing_follow_slot_order(self):
        """Iteration yields the three slots and indexing reads the requested world."""
        slots = PerSlot(low=1, best_estimate=2, high=3)
        assert list(slots) == [Slot.LOW, Slot.BEST_ESTIMATE, Slot.HIGH]
        assert list(slots.values()) == [1, 2, 3]
        assert slots[Slot.BEST_ESTIMATE] == 2
        assert slots["high"] == 3


class TestNoStringKeyedSlotDictionaries:
    """A source scan: slot spelling, slot-name tables and ad-hoc band helpers live only in the codec."""

    #: Whole files allowed to spell the stored keys, with the reason. Only the codec itself.
    CODEC_ALLOW_LIST: ClassVar = {
        "contracts/uncertainty.py": "defines Slot and PerSlot; the one place the slot key spelling lives",
    }
    #: Qualified functions allowed to parse document band keys, keyed by path.
    BAND_PARSER_ALLOW_LIST: ClassVar = {
        "economics/views.py": {"_value_band"},
        "contracts/provenance.py": {"ParameterProvenance.from_json"},
    }
    FORBIDDEN_HELPER_NAMES: ClassVar = {
        "SLOT_NAMES",
        "_SlotAccessors",
        "_ordered_band",
        "_negated_band",
        "_negated_slots",
        "_band_of",
        "_band",
    }
    SLOT_KEY_STRINGS: ClassVar = {"low", "best_estimate", "high"}
    BAND_FIELD_NAMES: ClassVar = {"minimum", "best_estimate", "maximum"}

    @classmethod
    def violations(cls, path: Path, relative: str) -> list[str]:
        """Return the forbidden slot dictionaries and helpers found in one Python file."""
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=relative)
        found: list[str] = []
        allowed_functions = cls.BAND_PARSER_ALLOW_LIST.get(relative, set())

        class Scanner(ast.NodeVisitor):
            """AST walk over one module, skipping docstrings so prose may name worlds."""

            def __init__(self) -> None:
                """Initialize an empty qualified-name scope stack."""
                self.scope: list[str] = []

            def _allowed_here(self) -> bool:
                """True inside a parser function explicitly allowed to read band keys."""
                return ".".join(self.scope) in allowed_functions

            def _visit_body_without_docstring(self, body: list[ast.stmt]) -> None:
                """Visit a block's statements after its leading docstring."""
                start = 1 if (
                    body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)
                ) else 0
                for child in body[start:]:
                    self.visit(child)

            def _visit_scoped(self, body: list[ast.stmt], name: str) -> None:
                """Visit a class or function body with `name` on the qualified-name stack."""
                self.scope.append(name)
                self._visit_body_without_docstring(body)
                self.scope.pop()

            def visit_Module(self, node: ast.Module) -> None:  # pylint: disable=invalid-name
                """Visit a module body without its docstring."""
                self._visit_body_without_docstring(node.body)

            def visit_ClassDef(self, node: ast.ClassDef) -> None:  # pylint: disable=invalid-name
                """Visit a class body without its docstring and check its name."""
                self._check_name(node.name, node.lineno)
                self._visit_scoped(node.body, node.name)

            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # pylint: disable=invalid-name
                """Visit a function body without its docstring and check its name."""
                self._check_name(node.name, node.lineno)
                self._visit_scoped(node.body, node.name)

            def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:  # pylint: disable=invalid-name
                """Visit an async function body without its docstring and check its name."""
                self._check_name(node.name, node.lineno)
                self._visit_scoped(node.body, node.name)

            def _check_name(self, name: str, lineno: int) -> None:
                """Record a forbidden helper name defined or used in the module."""
                if name in cls.FORBIDDEN_HELPER_NAMES:
                    found.append(f"{relative}:{lineno}: forbidden slot helper {name!r}")

            def visit_Constant(self, node: ast.Constant) -> None:  # pylint: disable=invalid-name
                """Record a literal slot key outside the codec."""
                if (
                    not self._allowed_here()
                    and isinstance(node.value, str)
                    and node.value in cls.SLOT_KEY_STRINGS
                ):
                    found.append(
                        f"{relative}:{node.lineno}: carried literal slot key {node.value!r}"
                    )

            def visit_Name(self, node: ast.Name) -> None:  # pylint: disable=invalid-name
                """Check a name used in the module."""
                self._check_name(node.id, node.lineno)

            def visit_Attribute(self, node: ast.Attribute) -> None:  # pylint: disable=invalid-name
                """Check an attribute name and recurse into its receiver."""
                self._check_name(node.attr, node.lineno)
                self.generic_visit(node)

            def _check_band_table(self, names: set[str], node: ast.expr, kind: str) -> None:
                """Record a collection carrying a band-name table outside the codec."""
                if self._allowed_here():
                    return
                if len(names & cls.BAND_FIELD_NAMES) >= 2:
                    found.append(
                        f"{relative}:{node.lineno}: {kind} carrying band field names "
                        f"{sorted(names & cls.BAND_FIELD_NAMES)}"
                    )

            def visit_Dict(self, node: ast.Dict) -> None:  # pylint: disable=invalid-name
                """Record a dictionary keyed by band field names and recurse into its values."""
                names = {
                    item.value for item in [*node.keys, *node.values]
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                }
                self._check_band_table(names, node, "dict")
                self.generic_visit(node)

            def visit_List(self, node: ast.List) -> None:  # pylint: disable=invalid-name
                """Record a list that is a band-name table and recurse into its items."""
                names = {
                    item.value for item in node.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                }
                self._check_band_table(names, node, "list")
                self.generic_visit(node)

            def visit_Set(self, node: ast.Set) -> None:  # pylint: disable=invalid-name
                """Record a set that is a band-name table and recurse into its items."""
                names = {
                    item.value for item in node.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                }
                self._check_band_table(names, node, "set")
                self.generic_visit(node)

            def visit_Tuple(self, node: ast.Tuple) -> None:  # pylint: disable=invalid-name
                """Record a tuple that is a band-name table and recurse into its items."""
                names = {
                    item.value for item in node.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                }
                self._check_band_table(names, node, "tuple")
                self.generic_visit(node)

        Scanner().visit(tree)
        return found

    def test_slot_logic_lives_in_the_codec_only(self):
        """The economics package and the contracts spell slot keys and format bands only in the allow-listed codecs."""
        hisim = Path(__file__).resolve().parents[1] / "hisim"
        checked = 0
        violations: list[str] = []
        for path in sorted([*(hisim / "economics").rglob("*.py"), *(hisim / "contracts").rglob("*.py")]):
            relative = path.relative_to(hisim).as_posix()
            if relative in self.CODEC_ALLOW_LIST:
                continue
            checked += 1
            violations.extend(self.violations(path, relative))
        assert checked > 20, "the scan did not reach the economics package"
        assert not violations, "\n".join(violations)

    def test_a_violation_in_an_allow_listed_module_outside_its_parser_is_caught(self, tmp_path):
        """Allow-listing a parser function does not exempt the rest of its module."""
        path = tmp_path / "views.py"
        path.write_text(
            "def _value_band(value):\n"
            "    return ('min', 'best_estimate', 'max')\n"
            "\n"
            "def slot_dict():\n"
            "    return {'low': 1, 'best_estimate': 2, 'high': 3}\n",
            encoding="utf-8",
        )
        found = self.violations(path, "economics/views.py")
        lines = {int(item.split(":")[1]) for item in found}
        assert 5 in lines
        assert 2 not in lines

    def test_the_scan_detects_every_collection_kind_of_band_table(self, tmp_path):
        """Lists, sets, tuples, dicts and a literal best_estimate are all detected."""
        path = tmp_path / "example.py"
        path.write_text(
            "def a():\n"
            "    return ['minimum', 'maximum']\n"
            "def b():\n"
            "    return {'minimum', 'maximum'}\n"
            "def c():\n"
            "    return ('minimum', 'maximum')\n"
            "def d():\n"
            "    return {'minimum': 1, 'maximum': 2}\n"
            "def e():\n"
            "    return {'best_estimate': 1}\n",
            encoding="utf-8",
        )
        found = self.violations(path, "example.py")
        lines = {int(item.split(":")[1]) for item in found}
        assert {2, 4, 6, 8, 10} <= lines


class TestPerSlotReportingAndSerialization:
    """Per-slot round-trips and reporting edge cases across subsidies, curves, and levies."""

    def test_caps_binding_per_slot_round_trips_without_inventing_false_slots(self):
        """A non-empty caps verdict keeps all three slots; a missing slot is refused, not defaulted."""
        caps = PerSlot(False, False, True)
        award = SubsidyAward(
            scheme_id="DE_BEG_EM_HP_SPEED_2024",
            payout_kind=PayoutKind.UPFRONT_GRANT,
            upfront_amount=UncertainValue.exact(3000.0),
            caps_binding_per_slot=caps,
        )
        raw = SubsidyDecision(measure_subject="HeatPump", applied=[award]).to_json()
        assert raw["applied"][0]["caps_binding_per_slot"] == {
            "low": False,
            "best_estimate": False,
            "high": True,
        }
        restored = SubsidyCodecs.DECISION.from_json(raw)
        assert restored.applied[0].caps_binding_per_slot == caps
        assert restored.to_json()["applied"][0]["caps_binding_per_slot"] == {
            "low": False,
            "best_estimate": False,
            "high": True,
        }
        truncated = {
            **raw["applied"][0],
            "caps_binding_per_slot": {"low": False, "high": True},
        }
        with pytest.raises(ValueError, match="best_estimate"):
            SubsidyCodecs.DECISION.from_json({**raw, "applied": [truncated]})
        without_basis = {**raw["applied"][0], "caps_binding_per_slot": {}}
        assert SubsidyCodecs.DECISION.from_json({**raw, "applied": [without_basis]}).applied[0].caps_binding_per_slot is None

    def test_default_curves_are_missing_rather_than_a_flat_curve(self):
        """An uncomputed comparison draws no chart and refuses to read a savings curve."""
        zero = UncertainValue.exact(0.0)
        comparison = VariantComparison(
            reference_id="reference",
            variant_id="variant",
            perspective_id="gross",
            npv_delta_in_euro=zero,
            equivalent_annual_cost_delta_in_euro=zero,
            monthly_equivalent_cost_delta_in_euro=zero,
            npv_delta_by_subject={},
        )
        assert _payback_svg(comparison) == ""
        curves: PerSlot[List[float]] = PerSlot(low=[], best_estimate=[], high=[])
        comparison.cumulative_discounted_savings_in_euro = curves
        assert _payback_svg(comparison) == ""
        with pytest.raises(views.CostDataError, match="'low' cumulative savings curve"):
            _savings_curve(None, Slot.LOW, comparison)
        with pytest.raises(views.CostDataError, match="'low' cumulative savings curve"):
            _savings_curve(curves, Slot.LOW, comparison)

    def test_the_payback_chart_draws_only_the_worlds_with_curves(self):
        """Empty outer slots are skipped while a populated slot is still drawn."""
        zero = UncertainValue.exact(0.0)
        comparison = VariantComparison(
            reference_id="reference",
            variant_id="variant",
            perspective_id="gross",
            npv_delta_in_euro=zero,
            equivalent_annual_cost_delta_in_euro=zero,
            monthly_equivalent_cost_delta_in_euro=zero,
            npv_delta_by_subject={},
            cumulative_discounted_savings_in_euro=PerSlot(
                low=[-10.0, 5.0], best_estimate=[], high=None  # type: ignore[arg-type]
            ),
        )
        svg = _payback_svg(comparison)
        assert "LOW world" in svg
        assert "expected" not in svg
        assert "HIGH world" not in svg

    def test_partial_verdicts_do_not_claim_all_three_worlds(self):
        """Two agreeing known worlds must not speak for the unrecorded third."""
        levy = SimpleNamespace(
            binding_mechanism_by_slot=PerSlot(
                low="§559 general cap",
                best_estimate="§559 general cap",
                high=None,
            )
        )
        sentence = _levy_world_verdicts(levy)
        assert "all three worlds" not in sentence
        assert "best_estimate" in sentence and "low" in sentence
        assert "high" not in sentence

    def test_three_agreeing_verdicts_collapse_to_all_three_worlds(self):
        """When all three slots are known and equal, the compact sentence is true."""
        verdict = "§559 general cap"
        levy = SimpleNamespace(
            binding_mechanism_by_slot=PerSlot(
                low=verdict, best_estimate=verdict, high=verdict
            )
        )
        assert "in all three worlds" in _levy_world_verdicts(levy)
