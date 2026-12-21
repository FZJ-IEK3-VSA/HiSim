"""Default connections name their partner class and output by string, and every name resolves.

A default connection is wiring, not an import: a component says that it reads ``Weather.TemperatureOutside`` by
naming ``"Weather"`` and ``"TemperatureOutside"``. No component module may import another component just to write
that wiring down, and no importlib workaround may replace the import. The four PEP 562 lazy facades registered in
``system_docs/module_graph.yaml`` remain the one allowed use of importlib in ``hisim.components``, and only inside
their module-level ``__getattr__`` (owner decision amending Q6 of ``roadmap/hisim_seams_spec.html``).

This test builds every component class from every configuration it ships (including the boolean-conditional variants
and the charging controller) and checks that every named class, output and input exists in the declaring variant,
that component class names are unique, that load types and units agree per variant, that the exact default-connection
mapping matches the pinned table, and that the baseline no longer names the closed default-connection bead.
"""

from __future__ import annotations

import ast
import dataclasses
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Type, Union

import pytest
import yaml

from hisim.component import Component, ComponentConnection, ComponentInput, ComponentOutput
from hisim.components.simple_water_storage import SimpleWaterStorage
from hisim.config.channels import PortTypeCompatibility
from hisim.dynamic_component import DynamicComponent, DynamicComponentConnection
from hisim.simulationparameters import SimulationParameters
from tests.component_sweep import BuiltComponent, ComponentSweep

pytestmark = pytest.mark.base

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
COMPONENTS_ROOT = REPOSITORY_ROOT / "hisim" / "components"
MODULE_GRAPH_PATH = REPOSITORY_ROOT / "system_docs" / "module_graph.yaml"
BASELINE_PATH = REPOSITORY_ROOT / "tests" / "module_graph_baseline.yaml"
DEFAULT_CONNECTION_MAPPING_PATH = REPOSITORY_ROOT / "tests" / "default_connection_mapping.yaml"

#: Component classes that are abstract bases and are therefore never built themselves.
NON_INSTANTIABLE_COMPONENT_BASES = {SimpleWaterStorage}


@dataclasses.dataclass(frozen=True)
class StaticConnectionUse:
    """One static default connection with the exact built variant that declares it.

    Attributes:
        declaring_class_name: The class name of the component declaring the connection.
        declaring_label: The configuration label of the built variant declaring it.
        source_class_name: The partner class name the connection reads from.
        connection: The static default connection.
    """

    declaring_class_name: str
    declaring_label: str
    source_class_name: str
    connection: ComponentConnection


@dataclasses.dataclass(frozen=True)
class DynamicConnectionUse:
    """One dynamic default connection together with the component variant that declares it.

    Attributes:
        declaring_class_name: The class name of the component declaring the connection.
        declaring_label: The configuration label of the built variant declaring it.
        connection: The dynamic default connection.
        source_label: The configuration label of the exact source variant when the connection was generated for one,
            or None for a class-keyed dynamic declaration that may pair with any source variant.
    """

    declaring_class_name: str
    declaring_label: str
    connection: DynamicComponentConnection
    source_label: Optional[str] = None


class WitnessIndex:
    """What every component class declares, indexed by the exact configuration variant the sweep built.

    Attributes:
        classes: Every component class defined under ``hisim.components``, sorted by full name.
        class_by_name: The component classes by their short class name.
        built_class_names: The class names the sweep actually built.
        variants_by_class: The built configuration labels of each class, in sweep order.
        components_by_variant: The built component by ``(class name, label)``.
        outputs_by_variant: Every output by ``(class name, label)`` and field name.
        inputs_by_variant: Every input by ``(class name, label)`` and field name.
    """

    def __init__(self, built: Sequence[BuiltComponent]) -> None:
        """Build the class, variant, output and input index from the components the sweep built."""
        self.classes: List[Type[Component]] = list(ComponentSweep.component_classes())
        self.class_by_name: Dict[str, Type[Component]] = {cls.__name__: cls for cls in self.classes}
        self.built_class_names: Set[str] = {entry.component_class.__name__ for entry in built}
        self.variants_by_class: Dict[str, List[str]] = {}
        self.components_by_variant: Dict[Tuple[str, str], Component] = {}
        self.outputs_by_variant: Dict[Tuple[str, str], Dict[str, ComponentOutput]] = {}
        self.inputs_by_variant: Dict[Tuple[str, str], Dict[str, ComponentInput]] = {}
        for entry in built:
            class_name = entry.component_class.__name__
            variant_key = (class_name, entry.label)
            assert variant_key not in self.components_by_variant, (
                f"the sweep built {class_name} twice with the same configuration label {entry.label!r}"
            )
            self.variants_by_class.setdefault(class_name, []).append(entry.label)
            self.components_by_variant[variant_key] = entry.component
            self.outputs_by_variant[variant_key] = {output.field_name: output for output in entry.component.outputs}
            self.inputs_by_variant[variant_key] = {
                component_input.field_name: component_input for component_input in entry.component.inputs
            }

    def outputs_publishing(self, class_name: str, field_name: str) -> List[Tuple[str, ComponentOutput]]:
        """Return every built variant of ``class_name`` that publishes output ``field_name``.

        Args:
            class_name: The component class name.
            field_name: The output field name.

        Returns:
            Pairs of variant label and output, in sweep order; empty when no variant publishes it.
        """
        found: List[Tuple[str, ComponentOutput]] = []
        for label in self.variants_by_class.get(class_name, []):
            output = self.outputs_by_variant[(class_name, label)].get(field_name)
            if output is not None:
                found.append((label, output))
        return found


@pytest.fixture(name="built", scope="module")
def fixture_built() -> List[BuiltComponent]:
    """Every component class built from each configuration it ships."""
    return ComponentSweep.built_components(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600))


@pytest.fixture(name="index", scope="module")
def fixture_index(built: List[BuiltComponent]) -> WitnessIndex:
    """The classes, variants, outputs and inputs of every built component."""
    return WitnessIndex(built)


def _static_connections(built: Sequence[BuiltComponent]) -> Iterable[StaticConnectionUse]:
    """Yield every static default connection with its exact declaring class and configuration label."""
    for entry in built:
        for source_class_name, connections in entry.component.default_connections.items():
            for connection in connections:
                yield StaticConnectionUse(
                    declaring_class_name=entry.component_class.__name__,
                    declaring_label=entry.label,
                    source_class_name=source_class_name,
                    connection=connection,
                )


def _dynamic_connections(built: Sequence[BuiltComponent]) -> Iterable[DynamicConnectionUse]:
    """Yield every declared and generated dynamic default connection of the built component variants."""
    for entry in built:
        component = entry.component
        if not isinstance(component, DynamicComponent):
            continue
        for connections in component.dynamic_default_connections.values():
            for connection in connections:
                yield DynamicConnectionUse(entry.component_class.__name__, entry.label, connection)
        if type(component).default_connections_for is not DynamicComponent.default_connections_for:
            for source_entry in built:
                for connection in component.default_connections_for(source_entry.component):
                    yield DynamicConnectionUse(
                        entry.component_class.__name__,
                        entry.label,
                        connection,
                        source_label=source_entry.label,
                    )


def _module_name(path: Path) -> Tuple[str, bool]:
    """Return the dotted module name of a file under hisim/ and whether it is a package __init__."""
    relative = path.relative_to(REPOSITORY_ROOT).with_suffix("")
    parts = list(relative.parts)
    is_package = parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    return ".".join(parts), is_package


def _component_module_names() -> Set[str]:
    """Return every module of hisim.components that defines a Component subclass."""
    modules = set()
    for cls in ComponentSweep.component_classes():
        modules.add(cls.__module__)
    return modules


def _is_component_module(module: str, component_modules: Set[str]) -> bool:
    """Whether ``module`` is a component module or the package containing one."""
    return any(component_module == module or component_module.startswith(module + ".") for component_module in component_modules)


def _importlib_aliases(tree: ast.AST) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Map local import aliases to the canonical importlib/builtins module or function they name."""
    module_aliases: Dict[str, str] = {}
    function_aliases: Dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in {"importlib", "builtins"}:
                    module_aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in {"importlib", "builtins"}:
            for alias in node.names:
                if alias.name == "*":
                    continue
                function_aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return module_aliases, function_aliases


def _is_getattr_import_access(
    call: ast.Call, module_aliases: Mapping[str, str], function_aliases: Mapping[str, str]
) -> bool:
    """Whether a call asks getattr for ``import_module`` or ``__import__``."""
    function = call.func
    is_getattr = (
        isinstance(function, ast.Name)
        and function_aliases.get(function.id, function.id) in {"getattr", "builtins.getattr"}
    ) or (
        isinstance(function, ast.Attribute)
        and function.attr == "getattr"
        and isinstance(function.value, ast.Name)
        and module_aliases.get(function.value.id) == "builtins"
    )
    if not is_getattr or len(call.args) < 2:
        return False
    name_argument = call.args[1]
    return (
        isinstance(name_argument, ast.Constant)
        and isinstance(name_argument.value, str)
        and name_argument.value in {"import_module", "__import__"}
    )


def _is_importlib_call(call: ast.Call, module_aliases: Mapping[str, str], function_aliases: Mapping[str, str]) -> bool:
    """Whether ``call`` invokes an importlib/builtins import function directly or through an alias or getattr."""
    function = call.func
    if _is_getattr_import_access(call, module_aliases, function_aliases):
        return True
    if isinstance(function, ast.Name):
        target = function_aliases.get(function.id, function.id)
        return target in {
            "importlib.import_module",
            "importlib.__import__",
            "builtins.__import__",
            "import_module",
            "__import__",
        }
    if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name):
        module_name = module_aliases.get(function.value.id)
        if module_name == "importlib":
            return True
        if module_name == "builtins" and function.attr == "__import__":
            return True
    if isinstance(function, ast.Call) and _is_getattr_import_access(function, module_aliases, function_aliases):
        return True
    return False


def _importlib_calls(tree: ast.AST) -> List[int]:
    """Return the line numbers of every importlib or __import__ access in a syntax tree."""
    module_aliases, function_aliases = _importlib_aliases(tree)
    lines: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_importlib_call(node, module_aliases, function_aliases):
            lines.add(node.lineno)
    return sorted(lines)


def _registered_lazy_facades() -> Set[Path]:
    """Return the component lazy facades registered in the module graph."""
    document = yaml.safe_load(MODULE_GRAPH_PATH.read_text(encoding="utf-8"))
    registries = document.get("registries", {})
    facades: Set[Path] = set()
    for module_name, registry in registries.items():
        if not module_name.startswith("hisim.components"):
            continue
        if "lazy facade (PEP 562)" not in registry.get("reason", ""):
            continue
        package_path = COMPONENTS_ROOT.joinpath(*module_name.split(".")[2:])
        candidate = package_path / "__init__.py"
        if not candidate.exists():
            candidate = package_path.with_suffix(".py")
        assert candidate.exists(), f"registered lazy facade '{module_name}' has no source file at {candidate}"
        facades.add(candidate.resolve())
    assert facades, "the module graph registers at least the weather lazy facade"
    return facades


def _module_getattr_ranges(tree: ast.Module) -> List[Tuple[int, int]]:
    """Return the inclusive line ranges of the module-level ``__getattr__`` definitions."""
    ranges: List[Tuple[int, int]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "__getattr__":
            end_line = node.end_lineno if node.end_lineno is not None else node.lineno
            ranges.append((node.lineno, end_line))
    return ranges


def _connection_constructor_call(node: ast.AST) -> bool:
    """Whether a node is a call constructing a static or dynamic component connection."""
    if not isinstance(node, ast.Call):
        return False
    function = node.func
    name = function.id if isinstance(function, ast.Name) else function.attr if isinstance(function, ast.Attribute) else ""
    return name in {"ComponentConnection", "DynamicComponentConnection"}


def _declared_import_aliases(tree: ast.Module, current_module: str, is_package: bool) -> Dict[str, str]:
    """Map local names imported from hisim.components to the module or class they name."""
    import_aliases: Dict[str, str] = {}

    def resolve_target(module: Optional[str], level: int) -> str:
        if level == 0:
            return module or ""
        parts = current_module.split(".")
        if not is_package:
            parts = parts[:-1]
        parts = parts[: len(parts) - (level - 1)]
        if module:
            parts.append(module)
        return ".".join(parts)

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            target_module = resolve_target(node.module, node.level)
            if not target_module.startswith("hisim.components"):
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                local_name = alias.asname or alias.name
                nested = target_module + "." + alias.name
                candidate_path = COMPONENTS_ROOT.joinpath(*nested.split(".")[2:])
                points_to_module = (candidate_path / "__init__.py").exists() or candidate_path.with_suffix(".py").exists()
                import_aliases[local_name] = nested if points_to_module else target_module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if not alias.name.startswith("hisim.components"):
                    continue
                if alias.asname:
                    import_aliases[alias.asname] = alias.name
                else:
                    root = alias.name.split(".")[0]
                    import_aliases[root] = alias.name
    return import_aliases


FunctionNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]


def _default_connection_functions(tree: ast.Module) -> List[Tuple[FunctionNode, Optional[str]]]:
    """Return every default-connection method and every method constructing a connection, with its class name."""
    found: List[Tuple[FunctionNode, Optional[str]]] = []
    seen: Set[int] = set()

    def consider(function: FunctionNode, class_name: Optional[str]) -> None:
        if id(function) in seen:
            return
        name = getattr(function, "name", "")
        constructs = any(_connection_constructor_call(node) for node in ast.walk(function))
        if name.startswith("get_default_connections") or constructs:
            seen.add(id(function))
            found.append((function, class_name))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            consider(node, None)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    consider(item, node.name)
    return found


def _name_roots(node: ast.AST) -> Set[str]:
    """Return every identifier used as a name in an expression, including roots of attributes."""
    names: Set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
    return names


def _referenced_identifiers(node: ast.AST) -> Set[str]:
    """Return every name and attribute identifier referenced in an expression."""
    names: Set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
    return names


def _class_body_assignments(class_node: ast.ClassDef) -> List[Tuple[str, ast.AST]]:
    """Return the ``(target name, value expression)`` pairs assigned directly in a class body."""
    assignments: List[Tuple[str, ast.AST]] = []
    for item in class_node.body:
        if isinstance(item, ast.Assign):
            for target in item.targets:
                if isinstance(target, ast.Name):
                    assignments.append((target.id, item.value))
                elif isinstance(target, (ast.Tuple, ast.List)):
                    for element in target.elts:
                        if isinstance(element, ast.Name):
                            assignments.append((element.id, item.value))
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name) and item.value is not None:
            assignments.append((item.target.id, item.value))
        elif isinstance(item, ast.AugAssign) and isinstance(item.target, ast.Name):
            assignments.append((item.target.id, item.value))
    return assignments


def test_no_component_module_calls_importlib_outside_registered_lazy_facades() -> None:
    """Catches importlib used to dodge a circular import outside a registered PEP 562 lazy facade's __getattr__."""
    registered_facades = _registered_lazy_facades()
    getattr_ranges: Dict[Path, List[Tuple[int, int]]] = {}
    for path in registered_facades:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        ranges = _module_getattr_ranges(tree)
        assert ranges, f"registered lazy facade {path.relative_to(REPOSITORY_ROOT)} has no module-level __getattr__"
        getattr_ranges[path] = ranges

    offending: List[str] = []
    scanned = 0
    for path in sorted(COMPONENTS_ROOT.rglob("*.py")):
        scanned += 1
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        lines = _importlib_calls(tree)
        if not lines:
            continue
        resolved = path.resolve()
        allowed_ranges = getattr_ranges.get(resolved, [])
        outside = [
            line
            for line in lines
            if not any(start <= line <= end for start, end in allowed_ranges)
        ]
        if outside:
            offending.append(f"{path.relative_to(REPOSITORY_ROOT)}:{outside}")

    assert scanned > 0, "no component modules were scanned"
    assert not offending, (
        "importlib calls outside a registered lazy facade's module-level __getattr__:\n" + "\n".join(offending)
    )


@pytest.mark.parametrize(
    ("source", "expected_lines"),
    [
        (
            "import importlib as il\n"
            "il.import_module('hisim.components.weather')\n",
            [2],
        ),
        (
            "from importlib import import_module as load\n"
            "load('hisim.components.weather')\n",
            [2],
        ),
        (
            "from builtins import __import__ as builtin_import\n"
            "builtin_import('hisim.components.weather')\n",
            [2],
        ),
        (
            "import builtins as b\n"
            "b.__import__('hisim.components.weather')\n",
            [2],
        ),
        (
            "import importlib as il\n"
            "getattr(il, 'import_module')('hisim.components.weather')\n",
            [2],
        ),
        (
            "import builtins as b\n"
            "getattr(b, '__import__')('hisim.components.weather')\n",
            [2],
        ),
        (
            "from builtins import getattr as look_up\n"
            "import importlib as il\n"
            "look_up(il, 'import_module')('hisim.components.weather')\n",
            [3],
        ),
    ],
)
def test_importlib_scanner_resolves_aliases_and_getattr_forms(source: str, expected_lines: List[int]) -> None:
    """Catches the no-importlib guard missing an aliased or getattr-obtained import call."""
    assert _importlib_calls(ast.parse(source)) == expected_lines


def test_default_connection_methods_reference_no_partner_component_class() -> None:
    """Catches a default-connection method or class-body alias that names a partner through an import."""
    component_class_names = {cls.__name__ for cls in ComponentSweep.component_classes()}
    component_modules = _component_module_names()
    failures: List[str] = []
    checked = 0
    checked_class_body = 0

    for path in sorted(COMPONENTS_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        current_module, is_package = _module_name(path)
        import_aliases = _declared_import_aliases(tree, current_module, is_package)
        partner_aliases = {
            local_name
            for local_name, target in import_aliases.items()
            if target != current_module and _is_component_module(target, component_modules)
        }
        default_functions = _default_connection_functions(tree)
        for function, declaring_class_name in default_functions:
            checked += 1
            forbidden = (component_class_names - {declaring_class_name}) | partner_aliases
            forbidden -= {"Component", "DynamicComponent"}
            used = sorted(_name_roots(function) & forbidden)
            if used:
                failures.append(
                    f"{path.relative_to(REPOSITORY_ROOT)}:{function.lineno} "
                    f"{declaring_class_name}.{function.name} references {used}"
                )

        for class_node in (node for node in tree.body if isinstance(node, ast.ClassDef)):
            class_functions = [
                function
                for function, declaring_class_name in default_functions
                if declaring_class_name == class_node.name
            ]
            if not class_functions:
                continue
            assignments = _class_body_assignments(class_node)
            needed: Set[str] = set()
            for function in class_functions:
                needed |= _referenced_identifiers(function)
            relevant: List[Tuple[str, ast.AST]] = []
            consumed: Set[int] = set()
            changed = True
            while changed:
                changed = False
                for name, value in assignments:
                    if name not in needed or id(value) in consumed:
                        continue
                    consumed.add(id(value))
                    relevant.append((name, value))
                    needed |= _referenced_identifiers(value)
                    changed = True
            forbidden = (component_class_names - {class_node.name}) | partner_aliases
            forbidden -= {"Component", "DynamicComponent"}
            for name, value in relevant:
                checked_class_body += 1
                used = sorted(_name_roots(value) & forbidden)
                if used:
                    failures.append(
                        f"{path.relative_to(REPOSITORY_ROOT)}:{getattr(value, 'lineno', 0)} "
                        f"{class_node.name}.{name} references {used}"
                    )

    assert checked >= 80, f"expected the component default-connection methods and inline helper, found {checked}"
    assert checked_class_body > 0, "no class-body name feeding a default connection was scanned"
    assert not failures, "default connections reference partner component classes or modules:\n" + "\n".join(failures)


def test_dynamic_default_connections_name_their_source_class_by_string(
    built: List[BuiltComponent], index: WitnessIndex
) -> None:
    """Catches a DynamicComponentConnection still carrying a class object instead of its class name."""
    failures: List[str] = []
    checked = 0
    for use in _dynamic_connections(built):
        checked += 1
        dynamic_connection = use.connection
        source_component_class: object = dynamic_connection.source_component_class
        if not isinstance(source_component_class, str):
            failures.append(
                f"{use.declaring_class_name} carries a non-string source_component_class "
                f"{source_component_class!r} for {dynamic_connection.source_class_name}"
            )
        elif source_component_class != dynamic_connection.source_class_name:
            failures.append(
                f"{use.declaring_class_name} carries source_component_class {source_component_class!r} "
                f"beside source_class_name {dynamic_connection.source_class_name!r}"
            )
        if dynamic_connection.source_class_name not in index.class_by_name:
            failures.append(
                f"{use.declaring_class_name} names unknown source class {dynamic_connection.source_class_name!r}"
            )
    assert checked > 0, "the sweep found no dynamic default connections"
    assert not failures, "dynamic default connection source names:\n" + "\n".join(failures)


def test_every_default_connection_names_a_unique_existing_class_existing_output_and_input(
    built: List[BuiltComponent], index: WitnessIndex
) -> None:
    """Catches a typo in a default connection's class, output or input name, per declaring variant."""
    duplicate_names = sorted(
        name for name, count in Counter(cls.__name__ for cls in index.classes).items() if count > 1
    )
    assert index.classes, "the sweep found no component classes"
    assert not duplicate_names, f"component class names are not unique: {duplicate_names}"

    failures: List[str] = []
    static_count = 0
    for static_use in _static_connections(built):
        static_count += 1
        connection = static_use.connection
        if static_use.source_class_name not in index.class_by_name:
            failures.append(f"{static_use.declaring_class_name} names unknown source class {static_use.source_class_name!r}")
            continue
        if not index.outputs_publishing(static_use.source_class_name, connection.source_output_name):
            failures.append(
                f"{static_use.declaring_class_name} names missing source output "
                f"{static_use.source_class_name}.{connection.source_output_name}"
            )
        declaring_inputs = index.inputs_by_variant[(static_use.declaring_class_name, static_use.declaring_label)]
        if connection.target_input_name not in declaring_inputs:
            failures.append(
                f"{static_use.declaring_class_name} ({static_use.declaring_label}) names missing target input "
                f"{static_use.declaring_class_name}.{connection.target_input_name}"
            )

    dynamic_count = 0
    for dynamic_use in _dynamic_connections(built):
        dynamic_count += 1
        dynamic_connection = dynamic_use.connection
        if dynamic_connection.source_class_name not in index.class_by_name:
            failures.append(
                f"{dynamic_use.declaring_class_name} names unknown source class "
                f"{dynamic_connection.source_class_name!r}"
            )
            continue
        if dynamic_use.source_label is not None:
            source_outputs = index.outputs_by_variant[
                (dynamic_connection.source_class_name, dynamic_use.source_label)
            ]
            exists = dynamic_connection.source_component_field_name in source_outputs
        else:
            exists = bool(
                index.outputs_publishing(
                    dynamic_connection.source_class_name, dynamic_connection.source_component_field_name
                )
            )
        if not exists:
            failures.append(
                f"{dynamic_use.declaring_class_name} names missing dynamic source output "
                f"{dynamic_connection.source_class_name}.{dynamic_connection.source_component_field_name}"
            )

    assert static_count > 0, "the sweep found no static default connections"
    assert dynamic_count > 0, "the sweep found no dynamic default connections"
    assert not failures, "unknown classes, outputs or inputs in default connections:\n" + "\n".join(failures)


def test_every_default_connection_agrees_on_load_type_and_unit(
    built: List[BuiltComponent], index: WitnessIndex
) -> None:
    """Catches a default connection whose input and output disagree about load type or unit in any variant."""
    failures: List[str] = []
    static_count = 0
    for static_use in _static_connections(built):
        static_count += 1
        connection = static_use.connection
        declaring_inputs = index.inputs_by_variant[(static_use.declaring_class_name, static_use.declaring_label)]
        component_input = declaring_inputs.get(connection.target_input_name)
        outputs = index.outputs_publishing(static_use.source_class_name, connection.source_output_name)
        if component_input is None or not outputs:
            failures.append(
                f"{static_use.declaring_class_name} ({static_use.declaring_label}).{connection.target_input_name} "
                f"from {static_use.source_class_name}.{connection.source_output_name}: missing output or input"
            )
            continue
        disagreements: List[str] = []
        for source_label, output in outputs:
            if not (
                PortTypeCompatibility.load_types_agree(component_input.loadtype, output.load_type)
                and PortTypeCompatibility.units_agree(component_input.unit, output.unit)
            ):
                disagreements.append(
                    f"{source_label}:{(output.load_type.name, output.unit.name)}"
                )
        if disagreements:
            failures.append(
                f"{static_use.declaring_class_name} ({static_use.declaring_label}).{connection.target_input_name} "
                f"{(component_input.loadtype.name, component_input.unit.name)} disagrees with "
                f"{static_use.source_class_name}.{connection.source_output_name} {disagreements}"
            )

    dynamic_count = 0
    for dynamic_use in _dynamic_connections(built):
        dynamic_count += 1
        dynamic_connection = dynamic_use.connection
        if dynamic_use.source_label is not None:
            exact_output = index.outputs_by_variant[
                (dynamic_connection.source_class_name, dynamic_use.source_label)
            ].get(dynamic_connection.source_component_field_name)
            source_outputs = [(dynamic_use.source_label, exact_output)] if exact_output is not None else []
        else:
            source_outputs = index.outputs_publishing(
                dynamic_connection.source_class_name, dynamic_connection.source_component_field_name
            )
        if not source_outputs:
            failures.append(
                f"{dynamic_use.declaring_class_name} ({dynamic_use.declaring_label})."
                f"{dynamic_connection.source_component_field_name} from "
                f"{dynamic_connection.source_class_name}: missing source output"
            )
            continue
        # A class-keyed dynamic declaration may name a specific carrier (a gas meter feeding from a gas boiler), so
        # the declaration must agree with at least one source variant it can pair with; an exact source variant is
        # checked on its own.
        compatible_labels: List[str] = []
        published: List[str] = []
        for source_label, output in source_outputs:
            published.append(f"{source_label}:{(output.load_type.name, output.unit.name)}")
            if (
                PortTypeCompatibility.load_types_agree(dynamic_connection.source_load_type, output.load_type)
                and PortTypeCompatibility.units_agree(dynamic_connection.source_unit, output.unit)
            ):
                compatible_labels.append(source_label)
        if not compatible_labels:
            failures.append(
                f"{dynamic_use.declaring_class_name} ({dynamic_use.declaring_label})."
                f"{dynamic_connection.source_component_field_name} declares "
                f"{(dynamic_connection.source_load_type.name, dynamic_connection.source_unit.name)} but "
                f"{dynamic_connection.source_class_name} publishes {published}"
            )

    assert static_count > 0, "the sweep found no static default connections"
    assert dynamic_count > 0, "the sweep found no dynamic default connections"
    assert not failures, "load type or unit disagreements in default connections:\n" + "\n".join(failures)


def _static_mapping(built: Sequence[BuiltComponent]) -> Dict[str, Dict[str, List[List[str]]]]:
    """Return the exact static default-connection mapping by declaring class and configuration label."""
    mapping: Dict[str, Dict[str, List[List[str]]]] = {}
    for use in _static_connections(built):
        mapping.setdefault(use.declaring_class_name, {}).setdefault(use.declaring_label, []).append(
            [use.source_class_name, use.connection.source_output_name, use.connection.target_input_name]
        )
    return mapping


def _declared_dynamic_mapping(built: Sequence[BuiltComponent]) -> Dict[str, Dict[str, List[List[str]]]]:
    """Return the class-keyed dynamic default declarations by declaring class and configuration label."""
    mapping: Dict[str, Dict[str, List[List[str]]]] = {}
    for entry in built:
        component = entry.component
        if not isinstance(component, DynamicComponent):
            continue
        connections = [
            [
                connection.source_class_name,
                connection.source_component_field_name,
                connection.source_load_type.name,
                connection.source_unit.name,
            ]
            for class_connections in component.dynamic_default_connections.values()
            for connection in class_connections
        ]
        if connections:
            mapping.setdefault(entry.component_class.__name__, {})[entry.label] = connections
    return mapping


def _mapping_differences(
    actual: Mapping[str, Mapping[str, Mapping[str, List[List[str]]]]],
    expected: Mapping[str, Mapping[str, Mapping[str, List[List[str]]]]],
) -> List[str]:
    """Describe every class, label and connection list that differs between two mapping tables."""
    differences: List[str] = []
    for section in sorted(set(actual) | set(expected)):
        actual_classes = actual.get(section, {})
        expected_classes = expected.get(section, {})
        for class_name in sorted(set(actual_classes) | set(expected_classes)):
            actual_labels = actual_classes.get(class_name, {})
            expected_labels = expected_classes.get(class_name, {})
            for label in sorted(set(actual_labels) | set(expected_labels)):
                found = actual_labels.get(label)
                wanted = expected_labels.get(label)
                if found != wanted:
                    differences.append(
                        f"{section}.{class_name}[{label!r}]: expected {wanted!r}, found {found!r}"
                    )
    return differences


def test_default_connection_mapping_matches_the_pinned_table(built: List[BuiltComponent]) -> None:
    """Catches a refactor that rewires a connection to a different existing class, output or input."""
    expected = yaml.safe_load(DEFAULT_CONNECTION_MAPPING_PATH.read_text(encoding="utf-8"))
    assert isinstance(expected, dict) and set(expected) == {"static", "dynamic"}, (
        f"{DEFAULT_CONNECTION_MAPPING_PATH.relative_to(REPOSITORY_ROOT)} must have static and dynamic sections"
    )
    actual = {"static": _static_mapping(built), "dynamic": _declared_dynamic_mapping(built)}
    differences = _mapping_differences(actual, expected)
    assert not differences, (
        "default connection mapping differs from "
        f"{DEFAULT_CONNECTION_MAPPING_PATH.relative_to(REPOSITORY_ROOT)}:\n" + "\n".join(differences)
    )


def test_every_source_class_named_by_a_default_connection_is_built_by_the_sweep(
    built: List[BuiltComponent], index: WitnessIndex
) -> None:
    """Catches a named partner the sweep never built, which would let its output go unchecked."""
    named_sources: Set[str] = set()
    for static_use in _static_connections(built):
        named_sources.add(static_use.source_class_name)
    for dynamic_use in _dynamic_connections(built):
        named_sources.add(dynamic_use.connection.source_class_name)

    assert named_sources, "the sweep found no default connection naming a source class"
    unbuilt = sorted(named_sources - index.built_class_names)
    assert not unbuilt, f"source classes named by default connections were not built by the sweep: {unbuilt}"


def test_the_sweep_builds_every_component_class_except_abstract_bases(index: WitnessIndex) -> None:
    """Catches a component class left unbuilt, whose default connections would escape the generic check."""
    all_class_names = {cls.__name__ for cls in index.classes}
    base_names = {cls.__name__ for cls in NON_INSTANTIABLE_COMPONENT_BASES}
    missing = sorted(all_class_names - index.built_class_names - base_names)
    stale_bases = sorted(base_names & index.built_class_names)
    assert all_class_names, "the sweep found no component classes"
    assert not missing, f"component classes built from no configuration: {missing}"
    assert not stale_bases, f"abstract base classes unexpectedly built: {stale_bases}"
    for base_class in NON_INSTANTIABLE_COMPONENT_BASES:
        assert any(
            issubclass(other, base_class) and other is not base_class for other in index.classes
        ), f"{base_class.__name__} is exempted as an abstract base but has no component subclass"


def test_no_baseline_entry_names_the_closed_default_connection_bead() -> None:
    """Catches the baseline still carrying the closed bead or a component string-import entry."""
    document = yaml.safe_load(BASELINE_PATH.read_text(encoding="utf-8"))
    sections = ("imports", "type_checking_imports", "string_imports")
    entries: List[Tuple[str, Mapping[str, object]]] = []
    for section in sections:
        assert section in document and isinstance(document[section], list), f"baseline lacks section {section}"
        for entry in document[section]:
            entries.append((section, entry))
    assert entries, "the baseline is empty"

    closed_bead_entries = [
        f"{section}: {entry}" for section, entry in entries if entry.get("bead") == "hisim-repo-cleanup-o6a.15"
    ]
    component_string_imports = [
        f"{entry}"
        for section, entry in entries
        if section == "string_imports"
        and str(entry.get("importer", "")).startswith("hisim.components")
    ]
    assert not closed_bead_entries, "baseline still names hisim-repo-cleanup-o6a.15:\n" + "\n".join(closed_bead_entries)
    assert not component_string_imports, (
        "baseline still holds component string imports:\n" + "\n".join(component_string_imports)
    )
