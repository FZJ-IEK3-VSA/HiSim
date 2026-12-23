"""Default connections name their partner class and output by string, and every name resolves.

A default connection is wiring, not an import: a component says that it reads ``Weather.TemperatureOutside`` by
naming ``"Weather"`` and ``"TemperatureOutside"``, so that no component module imports another one only to write the
wiring down. A string has no import that fails when the partner is renamed, so this test takes its place: it builds
every component class from every configuration it ships and checks that every named class, output and input exists,
that load types and units agree, and that the whole mapping equals the pinned table.
"""

from __future__ import annotations

import ast
import dataclasses
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Type, Union

import pytest
import yaml

from hisim.component import Component, ComponentConnection, ComponentInput, ComponentOutput
from hisim.components.generic_boiler import GenericBoilerController
from hisim.components.simple_water_storage import SimpleWaterStorage
from hisim.config.channels import PortTypeCompatibility
from hisim.dynamic_component import DynamicComponent, DynamicComponentConnection
from hisim.simulationparameters import SimulationParameters
from tests.component_sweep import BuiltComponent, ComponentSweep

pytestmark = pytest.mark.base

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
COMPONENTS_ROOT = REPOSITORY_ROOT / "hisim" / "components"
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

    def inputs_declaring(self, class_name: str, field_name: str) -> List[ComponentInput]:
        """Return the input ``field_name`` of every built variant of ``class_name`` that declares it.

        A controller may name the hot-water storage in a variant without hot water: connecting the two then raises,
        which is wanted, so an input is misspelt only when no variant declares it.
        """
        declared = (self.inputs_by_variant[(class_name, label)].get(field_name) for label in self.variants_by_class.get(class_name, []))
        return [component_input for component_input in declared if component_input is not None]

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
        if not index.inputs_declaring(static_use.declaring_class_name, connection.target_input_name):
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
        own_input = index.inputs_by_variant[(static_use.declaring_class_name, static_use.declaring_label)].get(connection.target_input_name)
        declared_inputs = [own_input] if own_input else index.inputs_declaring(static_use.declaring_class_name, connection.target_input_name)
        component_input = next(iter(declared_inputs), None)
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


def _connection_mapping(built: Sequence[BuiltComponent]) -> Dict[str, Dict[str, Dict[str, List[List[Any]]]]]:
    """Return every default connection by section, declaring class and configuration label, as the pinned table states it.

    ``dynamic`` holds what a component declares for a class of partners, ``generated`` what the building and the
    electricity meter derive from the ports of a partner at hand; a partner whose variants give the same connection
    appears once.
    """
    mapping: Dict[str, Dict[str, Dict[str, List[List[Any]]]]] = {"static": {}, "dynamic": {}, "generated": {}}
    for static_use in _static_connections(built):
        mapping["static"].setdefault(static_use.declaring_class_name, {}).setdefault(static_use.declaring_label, []).append(
            [static_use.source_class_name, static_use.connection.source_output_name, static_use.connection.target_input_name]
        )
    for use in _dynamic_connections(built):
        section = mapping["dynamic" if use.source_label is None else "generated"]
        entries = section.setdefault(use.declaring_class_name, {}).setdefault(use.declaring_label, [])
        connection = use.connection
        entry = [
            connection.source_class_name,
            connection.source_component_field_name,
            connection.source_load_type.name,
            connection.source_unit.name,
            [tag.name for tag in connection.source_tags],
            connection.source_weight,
        ]
        if entry not in entries:
            entries.append(entry)
    return mapping


def _mapping_differences(
    actual: Mapping[str, Mapping[str, Mapping[str, List[List[Any]]]]],
    expected: Mapping[str, Mapping[str, Mapping[str, List[List[Any]]]]],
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
    differences = _mapping_differences(_connection_mapping(built), expected)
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


def test_a_boiler_controller_without_hot_water_refuses_a_hot_water_storage(index: WitnessIndex) -> None:
    """Catches a controller that is silently left unconnected beside a hot-water storage it does not control."""
    controller = index.components_by_variant[("GenericBoilerController", "modulating")]
    storage = next(entry for (name, _), entry in index.components_by_variant.items() if name == "SimpleDHWStorage")

    with pytest.raises(ValueError, match="has no input with the name " + GenericBoilerController.WaterTemperatureInputFromDHWStorage):
        controller.connect_only_predefined_connections(storage)
