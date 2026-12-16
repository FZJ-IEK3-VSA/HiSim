"""The survey of process-wide state stays complete, and every per-calculation item is reset.

A reused container runs several calculations in one process, so a new module-level cache, a lazy
class attribute, a memoized function or a warning filter must be classified in
``hisim.calculation_state.SURVEY`` when it is added, and deleted rows must be removed when the
state goes away. The scan below is the static half of the survey; the other half is the identity
test, ``tests/renovisor/test_calculation_order.py``, which runs the same calculations in different
orders and compares their outputs.
"""

from __future__ import annotations

import ast
import importlib
import json
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, Optional, Set

import pytest

from hisim import calculation_state
from hisim.calculation_scope import CalculationScope
from hisim.calculation_state import (
    RESET_NAMES,
    SCOPED_BY_WRITE_GUARD,
    SURVEY,
    StateKind,
    SurveyEntry,
    reset_per_calculation_state,
)
from hisim.write_guard import GuardMode

pytestmark = pytest.mark.base

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HISIM_ROOT = REPOSITORY_ROOT / "hisim"
BEADS_FILE = REPOSITORY_ROOT / ".beads" / "issues.jsonl"

#: Constructors whose result is mutable state shared by every calculation of the process.
STATEFUL_CALLS = frozenset({"dict", "list", "set", "defaultdict", "OrderedDict", "deque", "Counter", "ContextVar", "Lock", "local", "count", "Logger"})
MUTABLE_LITERALS = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
WARNING_FILTERS = frozenset({"filterwarnings", "simplefilter"})


def dotted(node: ast.AST) -> str:
    """Return the dotted spelling of a name, attribute or subscript, for a stable survey name."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    if isinstance(node, ast.Subscript):
        return f"{dotted(node.value)}[{ast.unparse(node.slice)}]"
    return ast.unparse(node)


def is_stateful_call(value: Optional[ast.expr]) -> bool:
    """Return whether an expression is a call that builds shared mutable state."""
    return isinstance(value, ast.Call) and (getattr(value.func, "id", None) or getattr(value.func, "attr", None)) in STATEFUL_CALLS


def is_stateful(value: Optional[ast.expr]) -> bool:
    """Return whether an initializer is a mutable literal, a stateful constructor or an unfilled cache."""
    if isinstance(value, MUTABLE_LITERALS):
        return True
    if isinstance(value, ast.Constant) and value.value is None:
        return True
    return is_stateful_call(value)


def module_name(path: Path) -> str:
    """Return the dotted module name of a Python file below the ``hisim`` package."""
    parts = list(path.relative_to(REPOSITORY_ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def is_cached(node: ast.FunctionDef) -> bool:
    """Return whether a function or method carries a memoizing decorator, not a per-instance cached property."""
    spellings = [ast.unparse(decorator) for decorator in node.decorator_list]
    return any("lru_cache" in spelling or "functools.cache" in spelling or spelling == "cache" for spelling in spellings)


def is_main_guard(node: ast.If) -> bool:
    """Return whether *node* is an ``if __name__ == '__main__':`` CLI entry guard."""
    return isinstance(node.test, ast.Compare) and ast.unparse(node.test) in ('__name__ == "__main__"', "__name__ == '__main__'")


def module_level_statements(statements: Iterable[ast.stmt]) -> Iterable[ast.stmt]:
    """Yield module-level statements, descending into ``if``/``try``/``with`` blocks but skipping ``__main__``."""
    for statement in statements:
        if isinstance(statement, ast.If) and is_main_guard(statement):
            continue
        yield statement
        if isinstance(statement, ast.If):
            yield from module_level_statements(statement.body)
            yield from module_level_statements(statement.orelse)
        elif isinstance(statement, ast.Try):
            yield from module_level_statements(statement.body)
            for handler in statement.handlers:
                yield from module_level_statements(handler.body)
            yield from module_level_statements(statement.orelse)
            yield from module_level_statements(statement.finalbody)
        elif isinstance(statement, ast.With):
            yield from module_level_statements(statement.body)


def state_names_in_source(module: str, source: str) -> FrozenSet[str]:
    """Return the survey names of every process-wide mutable state declared in one module's source.

    Args:
        module: The dotted name of the module the source belongs to.
        source: The module's Python source.

    Returns:
        The names, as ``<module>:<name>``, including class-level caches, runtime class writes and warning filters.
    """
    tree = ast.parse(source)
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    class_names = {node.name for node in classes}
    found: Set[str] = set()

    def add(name: str) -> None:
        """Record one survey name."""
        found.add(f"{module}:{name}")

    for statement in module_level_statements(tree.body):
        # Module-level names and module-level writes to an attribute (a registry, a library option).
        if isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    if not target.id.startswith("__") and is_stateful(statement.value):
                        add(target.id)
                elif isinstance(target, ast.Attribute) and target.attr == "__module__":
                    continue
                else:
                    add(dotted(target))
        # Module-level calls that fill registries or select a library backend (skip import-time assert_* checks).
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call) and isinstance(statement.value.func, ast.Attribute):
            if not statement.value.func.attr.startswith("assert_"):
                add(f"{dotted(statement.value.func)}()")

    for cls in classes:
        for statement in cls.body:
            if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
                continue
            annotation = ast.unparse(statement.annotation) if isinstance(statement, ast.AnnAssign) and statement.annotation else ""
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            for target in targets:
                if not isinstance(target, ast.Name) or not is_stateful(statement.value):
                    continue
                private = target.id.startswith("_") and not target.id.startswith("__")
                lazy_class_var = (
                    "ClassVar" in annotation
                    and isinstance(statement.value, ast.Constant)
                    and statement.value.value is None
                    and not target.id.isupper()
                )
                if private or is_stateful_call(statement.value) or lazy_class_var:
                    add(f"{cls.name}.{target.id}")

        # Runtime writes to cls.<attr> inside methods of cls, resolved to <ClassName>.<attr>.
        for node in ast.walk(cls):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "cls":
                        add(f"{cls.name}.{target.attr}")

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and is_cached(node):
            owners = [cls.name for cls in classes if node in cls.body]
            add(".".join(owners + [node.name]))
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id in class_names and target.attr != "__module__":
                    add(dotted(target))
                if isinstance(target, ast.Subscript) and dotted(target).startswith("os.environ"):
                    add(dotted(target))
                if isinstance(target, ast.Attribute) and target.attr in {"tempdir", "dont_write_bytecode"}:
                    add(dotted(target))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "warnings" and node.func.attr in WARNING_FILTERS:
                add(f"warnings.{node.func.attr}()")
        if isinstance(node, ast.Global):
            add("global " + " ".join(node.names))
    return frozenset(found)


def state_names_in_tree() -> FrozenSet[str]:
    """Return every survey name the static scan finds under ``hisim/``."""
    names: Set[str] = set()
    for path in sorted(HISIM_ROOT.rglob("*.py")):
        names.update(state_names_in_source(module_name(path), path.read_text(encoding="utf-8")))
    return frozenset(names)


def survey_by_name() -> Dict[str, SurveyEntry]:
    """Return the survey's rows by name, refusing a duplicate row."""
    rows = {entry.name: entry for entry in SURVEY}
    assert len(rows) == len(SURVEY), "the module-state survey has a duplicate row"
    return rows


def test_every_scanned_state_has_a_survey_row_and_no_row_is_stale() -> None:
    """Bidirectional sync: unclassified new state fails the build, and stale non-library SURVEY rows fail too."""
    survey = survey_by_name()
    scanned = state_names_in_tree()
    non_library_survey = {name for name in survey if not name.startswith("library:")}
    unknown = sorted(scanned - non_library_survey)
    stale = sorted(non_library_survey - scanned)
    assert not unknown, "unclassified process-wide state (add a row to hisim/calculation_state.py SURVEY): " + "; ".join(unknown)
    assert not stale, "stale rows in hisim/calculation_state.py SURVEY (state no longer exists in hisim/): " + "; ".join(stale)


def test_every_per_calculation_and_leak_row_meets_its_contract() -> None:
    """Every PER_CALCULATION row names a reset or WriteGuard scope, and every LEAK names an existing bead."""
    survey = survey_by_name()
    bead_ids = {json.loads(line)["id"] for line in BEADS_FILE.read_text(encoding="utf-8").splitlines() if line.strip()}
    for entry in SURVEY:
        if entry.kind is StateKind.PER_CALCULATION:
            assert entry.reset_name in (*RESET_NAMES, SCOPED_BY_WRITE_GUARD)
        elif entry.kind is StateKind.LEAK:
            assert entry.tracked in bead_ids, f"LEAK row {entry.name!r} points to unknown bead {entry.tracked!r}"
    assert all(survey[name].reset_name == name for name in RESET_NAMES), "a reset name does not own its state"


def test_every_reset_is_registered_by_its_owner_module() -> None:
    """Removing one module's registration leaves a per-calculation item set by the previous calculation."""
    for owner in (
        "hisim.log",
        "hisim.result_path_provider",
        "hisim.utils",
        "hisim.components.pylpg_workspace",
        "hisim.economics.evaluator",
    ):
        importlib.import_module(owner)

    assert calculation_state.registered_resets() == RESET_NAMES


def test_the_scan_catches_caches_in_if_blocks_and_warning_filters() -> None:
    """The scan catches a cache in a module-level if/try block, a lazy class cache, a memo, a global and a warning filter."""
    source = (
        "import functools, warnings\n"
        "from typing import ClassVar\n"
        "if True:\n"
        "    _guarded_cache: dict = {}\n"
        "class Thing:\n"
        "    _lazy: ClassVar[list] = []\n"
        "    CONSTANT: ClassVar[float | None] = None\n"
        "    @functools.lru_cache(maxsize=2)\n"
        "    def memo(self, number):\n"
        "        global _counter\n"
        "        warnings.filterwarnings('ignore')\n"
        "        return number\n"
    )
    assert state_names_in_source("hisim.example", source) == frozenset(
        {
            "hisim.example:_guarded_cache",
            "hisim.example:Thing._lazy",
            "hisim.example:Thing.memo",
            "hisim.example:global _counter",
            "hisim.example:warnings.filterwarnings()",
        }
    )


def test_calculation_scope_resets_every_registered_state_and_preserves_pre_scope_logger(tmp_path: Path) -> None:
    """Opening a top-level scope resets all 5 registered items while preserving pre-scope logger buffers and level."""
    from hisim import log  # pylint: disable=import-outside-toplevel
    from hisim.components.pylpg_workspace import PylpgWorkspace  # pylint: disable=import-outside-toplevel
    from hisim.economics.evaluator import _PriceBasisYearWarnings  # pylint: disable=import-outside-toplevel
    from hisim.result_path_provider import ResultPathProviderSingleton  # pylint: disable=import-outside-toplevel
    from hisim.utils import InstanceCounterMeta  # pylint: disable=import-outside-toplevel

    # Seed warn-once sets, instance counter, and a stale provider; leave logger before_result_dir_created=True with a buffer.
    _PriceBasisYearWarnings.WARNED.add(("IE", "simulation year", 2019, 2026))
    PylpgWorkspace._reported_preinstallation_problems.add("a problem of the previous calculation")  # pylint: disable=protected-access
    for _ in range(5):
        next(InstanceCounterMeta.ids)
    log.logger.reset()
    log.logger.logging_level = 4
    log.logger.log_buffer = "pre-scope line\n"
    try:
        with CalculationScope.open("unit-test", run_directory=tmp_path / "run", mode=GuardMode.ENFORCE):
            assert not _PriceBasisYearWarnings.WARNED
            assert not PylpgWorkspace._reported_preinstallation_problems  # pylint: disable=protected-access
            assert next(InstanceCounterMeta.ids) == 1
            assert log.logger.logging_level == 4
            assert log.logger.log_buffer == "pre-scope line\n"
            result_dir = ResultPathProviderSingleton().get_result_directory_name()
            assert result_dir is not None and Path(result_dir) == tmp_path / "run"

        # If a previous run left logger already set up (before_result_dir_created=False), reset_per_calculation_state clears it.
        log.logger.before_result_dir_created = False
        log.logger.log_buffer = "stale buffer"
        reset_per_calculation_state()
        assert log.logger.before_result_dir_created
        assert log.logger.log_buffer == ""
    finally:
        _PriceBasisYearWarnings.WARNED.clear()
        PylpgWorkspace._reported_preinstallation_problems.clear()  # pylint: disable=protected-access
        ResultPathProviderSingleton.reset()
        log.logger.reset()


def test_window_irradiance_cache_key_depends_on_every_input() -> None:
    """Changing any one of the nine weather, geometry or albedo inputs misses the pure window irradiance memo."""
    # pylint: disable=import-outside-toplevel,too-many-function-args,missing-kwoa
    from hisim.components.building.window import _plane_of_array_global_irradiance_in_watt_per_m2

    base = {
        "sun_azimuth_in_degree": 180.0,
        "direct_normal_irradiance_in_watt_per_m2": 500.0,
        "diffuse_horizontal_irradiance_in_watt_per_m2": 100.0,
        "global_horizontal_irradiance_in_watt_per_m2": 450.0,
        "direct_normal_irradiance_extra_in_watt_per_m2": 1360.0,
        "apparent_zenith_in_degree": 45.0,
        "window_tilt_angle_in_degree": 90.0,
        "window_azimuth_angle_in_degree": 180.0,
        "albedo": 0.2,
    }
    _plane_of_array_global_irradiance_in_watt_per_m2.cache_clear()
    first = _plane_of_array_global_irradiance_in_watt_per_m2(**base)
    assert _plane_of_array_global_irradiance_in_watt_per_m2(**base) == first
    assert _plane_of_array_global_irradiance_in_watt_per_m2.cache_info().hits == 1

    for key, delta in [
        ("sun_azimuth_in_degree", 10.0),
        ("direct_normal_irradiance_in_watt_per_m2", 50.0),
        ("diffuse_horizontal_irradiance_in_watt_per_m2", 20.0),
        ("global_horizontal_irradiance_in_watt_per_m2", 30.0),
        ("direct_normal_irradiance_extra_in_watt_per_m2", 10.0),
        ("apparent_zenith_in_degree", 5.0),
        ("window_tilt_angle_in_degree", -10.0),
        ("window_azimuth_angle_in_degree", -30.0),
        ("albedo", 0.1),
    ]:
        before_misses = _plane_of_array_global_irradiance_in_watt_per_m2.cache_info().misses
        _plane_of_array_global_irradiance_in_watt_per_m2(**{**base, key: base[key] + delta})
        assert _plane_of_array_global_irradiance_in_watt_per_m2.cache_info().misses == before_misses + 1
