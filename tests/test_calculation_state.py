"""The survey of process-wide state stays complete, and every per-calculation item is reset.

A reused container runs several calculations in one process, so a new module-level cache, a lazy
class attribute or a memoized function must be classified in ``hisim.calculation_state.SURVEY``
when it is added. The scan below is the static half of the survey: it finds every declaration of
process-wide mutable state under ``hisim/`` and names any one that the survey has no row for. The
other half is the identity test, ``tests/renovisor/test_calculation_order.py``, which runs the same
calculations in different orders and compares their outputs.

Import-time metadata (``__all__``, ``__version__``, ...) is skipped: it is read-only package
metadata, not state a calculation can fill. Class-scoped constant tables written as literals and
dataclass field defaults are skipped too: they are immutable by convention and live on the class,
not in a cache that a calculation writes. A new *cache* -- a private class attribute, a stateful
constructor, a memoized function, a global statement or a library setting -- is found.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, FrozenSet, Optional, Set

import pytest

from hisim import calculation_state
from hisim.calculation_state import RESET_NAMES, SURVEY, StateKind, SurveyEntry, reset_per_calculation_state

pytestmark = pytest.mark.base

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
HISIM_ROOT = REPOSITORY_ROOT / "hisim"

#: Constructors whose result is mutable state shared by every calculation of the process.
STATEFUL_CALLS = frozenset({"dict", "list", "set", "defaultdict", "OrderedDict", "deque", "Counter", "ContextVar", "Lock", "local", "count", "Logger"})
MUTABLE_LITERALS = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)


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


def state_names_in_source(module: str, source: str) -> FrozenSet[str]:
    """Return the survey names of every process-wide mutable state declared in one module's source.

    Args:
        module: The dotted name of the module the source belongs to.
        source: The module's Python source.

    Returns:
        The names, as ``<module>:<name>``, including class-level caches and runtime writes.
    """
    tree = ast.parse(source)
    class_names = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    found: Set[str] = set()

    def add(name: str) -> None:
        """Record one survey name."""
        found.add(f"{module}:{name}")

    for statement in tree.body:
        # Module-level names and module-level writes to an attribute (a registry, a library option).
        if isinstance(statement, (ast.Assign, ast.AnnAssign)):
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    if not target.id.startswith("__") and is_stateful(statement.value):
                        add(target.id)
                else:
                    add(dotted(target))
        # Module-level calls that fill registries or select a library backend.
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call) and isinstance(statement.value.func, ast.Attribute):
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
                lazy_class_var = "ClassVar" in annotation and isinstance(statement.value, ast.Constant) and statement.value.value is None
                if private or is_stateful_call(statement.value) or lazy_class_var:
                    add(f"{cls.name}.{target.id}")

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and is_cached(node):
            owners = [cls.name for cls in classes if node in cls.body]
            add(".".join(owners + [node.name]))
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and (target.value.id == "cls" or target.value.id in class_names):
                    add(dotted(target))
                if isinstance(target, ast.Subscript) and dotted(target).startswith("os.environ"):
                    add(dotted(target))
                if isinstance(target, ast.Attribute) and target.attr in {"tempdir", "dont_write_bytecode"}:
                    add(dotted(target))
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


def test_every_scanned_state_has_a_survey_row() -> None:
    """A new module-level cache that nobody classified fails the build, naming the declaration."""
    survey = survey_by_name()
    unknown = sorted(state_names_in_tree() - set(survey))
    assert not unknown, "unclassified process-wide state (add a row to hisim/calculation_state.py SURVEY): " + "; ".join(unknown)


def test_every_per_calculation_row_names_its_reset() -> None:
    """A per-calculation item with no registered reset would survive into the next calculation."""
    survey = survey_by_name()
    missing = sorted(entry.name for entry in SURVEY if entry.kind is StateKind.PER_CALCULATION and entry.reset_name not in RESET_NAMES)
    assert not missing, "per-calculation state without a reset: " + ", ".join(missing)
    assert all(survey[name].reset_name == name for name in RESET_NAMES), "a reset name does not own its state"


def test_every_reset_is_registered_by_its_owner_module() -> None:
    """Removing one module's registration leaves a per-calculation item set by the previous calculation."""
    from hisim import log, result_path_provider, utils, write_guard  # pylint: disable=unused-import
    from hisim.components import pylpg_workspace  # pylint: disable=unused-import
    from hisim.economics import evaluator  # pylint: disable=unused-import

    assert calculation_state.registered_resets() == tuple(sorted(RESET_NAMES))


def test_the_scan_names_a_new_module_level_cache() -> None:
    """The scan refuses a new cache, a lazy class cache and a global statement in synthetic source."""
    source = (
        "import functools\n"
        "from typing import ClassVar\n"
        "_new_cache: dict = {}\n"
        "class Thing:\n"
        "    _lazy: ClassVar[list] = []\n"
        "    @functools.lru_cache(maxsize=2)\n"
        "    def memo(self, number):\n"
        "        global _counter\n"
        "        return number\n"
    )
    assert state_names_in_source("hisim.example", source) == frozenset(
        {"hisim.example:_new_cache", "hisim.example:Thing._lazy", "hisim.example:Thing.memo", "hisim.example:global _counter"}
    )


def test_the_reset_clears_every_warn_once_flag_of_a_calculation() -> None:
    """Without the reset the second calculation would silently lose the warnings of the first."""
    from hisim import log  # pylint: disable=reimported
    from hisim.components.pylpg_workspace import PylpgWorkspace
    from hisim.economics.evaluator import _PriceBasisYearWarnings

    _PriceBasisYearWarnings.WARNED.add(("IE", "simulation year", 2019, 2026))
    PylpgWorkspace._reported_preinstallation_problems.add("a problem of the previous calculation")  # pylint: disable=protected-access
    log.logger.log_buffer = "a buffered line of the previous calculation"

    reset_per_calculation_state()

    assert not _PriceBasisYearWarnings.WARNED
    assert not PylpgWorkspace._reported_preinstallation_problems  # pylint: disable=protected-access
    assert log.logger.log_buffer == ""
