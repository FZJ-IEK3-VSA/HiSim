"""AST extraction stage for the duplicate-purpose scanner.

The extract stage parses every Python file under the scanned package, emits one record per
documented function or method and resolves class ancestry so the candidates stage can drop
overrides. Parse and read errors fail fast instead of silently dropping a source file.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import subprocess  # nosec B404 -- only lists tracked files with the local git binary
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from scripts.duplicate_purposes.models import (
    DuplicatePurposeError,
    ExtractionDefaults,
    ExtractionSummary,
    FunctionPurpose,
    PurposeText,
    SkipRules,
    _function_arguments,
)


class _LocalNameCollector(ast.NodeVisitor):
    """Collect names bound in one function scope, in first-binding order.

    The names become positional placeholders in the normalised body hash, so two functions that
    differ only in local variable names still produce the same hash while a changed operator does
    not.
    """

    def __init__(self) -> None:
        """Start with no names collected."""
        self.names: List[str] = []
        self._seen: Set[str] = set()

    def add(self, name: str) -> None:
        """Record a bound name once, keeping its first-binding position."""
        if name and name not in self._seen:
            self._seen.add(name)
            self.names.append(name)

    def visit_arg(self, node: ast.arg) -> None:
        """Collect a parameter name."""
        self.add(node.arg)

    def visit_Name(self, node: ast.Name) -> None:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Collect names bound or deleted by assignments, loops and comprehensions."""
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.add(node.id)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Collect a nested function's name without descending into its own scope."""
        self.add(node.name)

    def visit_AsyncFunctionDef(  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        self, node: ast.AsyncFunctionDef
    ) -> None:
        """Collect a nested coroutine's name without descending into its own scope."""
        self.add(node.name)

    def visit_Lambda(self, node: ast.Lambda) -> None:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Keep a lambda in its own scope out of the enclosing function's bound names."""
        del node

    def visit_ClassDef(self, node: ast.ClassDef) -> None:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Collect a nested class's name without descending into its own scope."""
        self.add(node.name)

    def visit_Import(self, node: ast.Import) -> None:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Collect local import bindings."""
        for alias in node.names:
            self.add(alias.asname or alias.name.split(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Collect names imported from another module."""
        for alias in node.names:
            if alias.name != "*":
                self.add(alias.asname or alias.name)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Collect an exception target name and continue into the handler body."""
        if node.name:
            self.add(node.name)
        self.generic_visit(node)


class _NameNormaliser(ast.NodeTransformer):
    """Replace local names by position and strip nested function docstrings from a body hash.

    The transformer works on a deep copy of the body and keeps a scope mapping for nested
    functions and lambdas, so name choices inside a nested scope stay explicit rather than
    leaking into the enclosing one.
    """

    def __init__(self, mapping: Dict[str, str], counter: List[int]) -> None:
        """Start with the name mapping of the enclosing scope and a shared counter."""
        self.mapping = dict(mapping)
        self.counter = counter

    def fresh_name(self) -> str:
        """Return the next positional placeholder name."""
        name = f"local_{self.counter[0]}"
        self.counter[0] += 1
        return name

    def visit_Name(self, node: ast.Name) -> ast.AST:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Rename a local variable reference to its positional placeholder."""
        if node.id in self.mapping:
            return ast.copy_location(ast.Name(id=self.mapping[node.id], ctx=node.ctx), node)
        return node

    def visit_arg(self, node: ast.arg) -> ast.AST:
        """Rename a parameter node to its positional placeholder."""
        if node.arg in self.mapping:
            node.arg = self.mapping[node.arg]
        return node

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.AST:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Rename an exception target while transforming its handler body."""
        if node.name and node.name in self.mapping:
            node.name = self.mapping[node.name]
        return self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> ast.AST:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Rename local import aliases while keeping the imported module name intact."""
        for alias in node.names:
            if alias.asname and alias.asname in self.mapping:
                alias.asname = self.mapping[alias.asname]
        return node

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.AST:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Rename local imported names that the enclosing scope binds."""
        for alias in node.names:
            if alias.asname and alias.asname in self.mapping:
                alias.asname = self.mapping[alias.asname]
            elif not alias.asname and alias.name in self.mapping:
                alias.asname = self.mapping[alias.name]
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Trim a nested function's docstring and normalise its own bound names."""
        return self._normalise_function(node)

    def visit_AsyncFunctionDef(  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        self, node: ast.AsyncFunctionDef
    ) -> ast.AST:
        """Trim a nested coroutine's docstring and normalise its own bound names."""
        return self._normalise_function(node)

    def _normalise_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST:
        """Normalise one nested function or coroutine in its own local-name scope.

        Decorators and defaults are visited in the enclosing scope, then the body is stripped of
        its docstring and visited under a fresh mapping for its parameters and local bindings.
        """
        if node.name in self.mapping:
            node.name = self.mapping[node.name]
        node.decorator_list = [self.visit(item) for item in node.decorator_list]
        node.args.defaults = [self.visit(item) for item in node.args.defaults]
        node.args.kw_defaults = [self.visit(item) if item is not None else None for item in node.args.kw_defaults]
        node.body = _strip_docstring(node.body)
        inner = self._inner_mapping(node.args, node.body)
        original = self.mapping
        self.mapping = inner
        try:
            for argument in _function_arguments(node.args):
                if argument.arg in self.mapping:
                    argument.arg = self.mapping[argument.arg]
            node.body = [self.visit(statement) for statement in node.body]
        finally:
            self.mapping = original
        return node

    def visit_Lambda(self, node: ast.Lambda) -> ast.AST:  # noqa: N802  # pylint: disable=invalid-name  # ast.NodeVisitor dispatch uses visit_<NodeName>
        """Normalise lambda parameters and body in their own nested scope."""
        node.args.defaults = [self.visit(item) for item in node.args.defaults]
        node.args.kw_defaults = [self.visit(item) if item is not None else None for item in node.args.kw_defaults]
        inner = self._inner_mapping(node.args, [ast.Expr(value=node.body)])
        original = self.mapping
        self.mapping = inner
        try:
            for argument in _function_arguments(node.args):
                if argument.arg in self.mapping:
                    argument.arg = self.mapping[argument.arg]
            node.body = self.visit(node.body)
        finally:
            self.mapping = original
        return node

    def _inner_mapping(self, arguments: ast.arguments, body: Sequence[ast.stmt]) -> Dict[str, str]:
        """Return the mapping for a nested scope, allocating fresh placeholders for its bound names."""
        collector = _LocalNameCollector()
        for argument in _function_arguments(arguments):
            collector.add(argument.arg)
        for statement in body:
            collector.visit(statement)
        mapping = dict(self.mapping)
        for name in collector.names:
            mapping[name] = self.fresh_name()
        return mapping


def _strip_docstring(body: Sequence[ast.stmt]) -> List[ast.stmt]:
    """Return the body without its leading string-expression docstring."""
    statements = list(body)
    if statements and isinstance(statements[0], ast.Expr) and isinstance(statements[0].value, ast.Constant):
        if isinstance(statements[0].value.value, str):
            return statements[1:]
    return statements


def _is_trivial_stub(body: Sequence[ast.stmt]) -> bool:
    """Return True for a placeholder body containing only ``pass``, ``...`` or ``raise NotImplementedError``."""
    if not body:
        return True
    if len(body) != 1:
        return False
    stmt = body[0]
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
        return True
    if isinstance(stmt, ast.Raise) and stmt.exc is not None:
        exc = stmt.exc.func if isinstance(stmt.exc, ast.Call) else stmt.exc
        if isinstance(exc, ast.Name) and exc.id == "NotImplementedError":
            return True
    return False


def normalised_body_hash(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Return the SHA-256 hash of a function's parameter shape and normalised body, or '' for stubs.

    The docstring is stripped and local variable names are replaced by position so two functions
    with the same parameter shape, defaults and operations produce the same hash even when their
    local names differ. Placeholder stubs (``pass``, ``...``, ``raise NotImplementedError``) return
    an empty hash so they do not flood the identical-body clone list.
    """
    body = copy.deepcopy(_strip_docstring(node.body))
    if _is_trivial_stub(body):
        return ""
    args_copy = copy.deepcopy(node.args)
    collector = _LocalNameCollector()
    for argument in _function_arguments(args_copy):
        collector.add(argument.arg)
    for statement in body:
        collector.visit(statement)
    counter = [0]
    mapping: Dict[str, str] = {}
    for name in collector.names:
        mapping[name] = f"local_{counter[0]}"
        counter[0] += 1
    normaliser = _NameNormaliser(mapping, counter)
    for argument in _function_arguments(args_copy):
        if argument.arg in mapping:
            argument.arg = mapping[argument.arg]
        argument.annotation = None
    args_copy.defaults = [normaliser.visit(item) for item in args_copy.defaults]
    args_copy.kw_defaults = [normaliser.visit(item) if item is not None else None for item in args_copy.kw_defaults]
    normalised = [normaliser.visit(statement) for statement in body]
    wrapper = ast.FunctionDef(
        name="_fn",
        args=args_copy,
        body=normalised,
        decorator_list=[],
        returns=None,
        type_comment=None,
        type_params=[],
    )
    serialised = ast.dump(wrapper, annotate_fields=True, include_attributes=False)
    return hashlib.sha256(serialised.encode("utf-8")).hexdigest()


def function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> Tuple[str, int, str]:
    """Return the rendered signature, parameter count and return annotation of a function.

    The signature is source text such as ``(value: int) -> int`` and is sent to the judge beside
    the purpose sentence and source.
    """
    arguments = node.args
    arguments_text = ast.unparse(arguments).strip()
    return_annotation = ast.unparse(node.returns) if node.returns is not None else ""
    signature = f"({arguments_text})"
    if return_annotation:
        signature = f"{signature} -> {return_annotation}"
    return signature, len(_function_arguments(arguments)), return_annotation


def count_code_lines(node: ast.FunctionDef | ast.AsyncFunctionDef, source_lines: Sequence[str]) -> int:
    """Return the number of non-blank, non-comment source lines excluding the docstring.

    The count starts at the first decorator line (or ``def`` line when undecorated) and ends at the
    node's last line so candidates can be reviewed for size.
    """
    start = min((decorator.lineno for decorator in node.decorator_list), default=node.lineno)
    end = node.end_lineno or node.lineno
    docstring_lines: Set[int] = set()
    if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
        if isinstance(node.body[0].value.value, str):
            first = node.body[0]
            docstring_lines.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    count = 0
    for line_number in range(start, min(end, len(source_lines)) + 1):
        if line_number in docstring_lines:
            continue
        stripped = source_lines[line_number - 1].strip()
        if not stripped or stripped.startswith("#"):
            continue
        count += 1
    return count


def _decorator_base_name(decorator: ast.expr) -> str:
    """Return the bare name of a decorator expression, looking through calls."""
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return ""


def _decorator_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> FrozenSet[str]:
    """Return the bare names of all decorators on a function."""
    return frozenset(_decorator_base_name(item) for item in node.decorator_list)


def skip_reason(node: ast.FunctionDef | ast.AsyncFunctionDef) -> Optional[str]:
    """Return why a function is skipped by design, or None when it should be extracted.

    The rule checks exact lifecycle and report hook names, dunder methods, name prefixes for
    connection, cost and preset builders, decorators and named-constructor classmethods.
    """
    name = node.name
    if name in SkipRules.REASON_BY_NAME:
        return SkipRules.REASON_BY_NAME[name]
    if name.startswith("__") and name.endswith("__"):
        return SkipRules.DUNDER_REASON
    for prefix, reason in SkipRules.REASON_BY_PREFIX.items():
        if name.startswith(prefix):
            return reason
    decorators = _decorator_names(node)
    for decorator, reason in SkipRules.REASON_BY_DECORATOR.items():
        if decorator in decorators:
            return reason
    if "classmethod" in decorators:
        for prefix in SkipRules.CONSTRUCTOR_CLASSMETHOD_PREFIXES:
            if name.startswith(prefix):
                return SkipRules.CONSTRUCTOR_REASON
    return None


def _module_name(relative_path: Path) -> Tuple[str, bool]:
    """Return the dotted module name of a package-relative path and whether it is a package init."""
    parts = list(relative_path.with_suffix("").parts)
    is_package = bool(parts) and parts[-1] == "__init__"
    if is_package:
        parts = parts[:-1]
    return ".".join(parts), is_package


def _source_files(root: Path, package: str) -> List[Path]:
    """Return the Python files of a package under a root, preferring git's tracked file list.

    Using ``git ls-files`` keeps the scan aligned with the repository and skips generated or
    untracked files; outside a git checkout it falls back to a recursive glob.
    """
    package_root = root / package
    if not package_root.is_dir():
        raise DuplicatePurposeError(f"package directory does not exist: {package_root}")
    tracked: List[Path] = []
    if (root / ".git").exists():
        try:
            completed = subprocess.run(
                ["git", "-C", str(root), "ls-files", "-z", "--", package],
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError:
            completed = None
        if completed is not None and completed.returncode == 0:
            for line in completed.stdout.split("\x00"):
                if not line:
                    continue
                candidate = root / line
                if candidate.suffix == ".py" and candidate.is_file():
                    tracked.append(candidate)
            if tracked:
                return sorted(tracked)
    files = [
        path
        for path in package_root.rglob("*.py")
        if path.is_file() and not ExtractionDefaults.SKIP_DIRECTORIES.intersection(path.relative_to(package_root).parts)
    ]
    return sorted(files)


def _parse_source(path: Path) -> Tuple[str, ast.Module]:
    """Read and parse one Python file, failing fast when it cannot be read or parsed.

    Args:
        path: Source file to read as UTF-8 and parse with ``ast``.

    Returns:
        The file's source text and its parsed module tree.

    Raises:
        DuplicatePurposeError: If the file cannot be read or decoded, or if its Python syntax is
            invalid; the message names the file and the underlying error.
    """
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise DuplicatePurposeError(f"cannot read source file {path}: {error}") from error
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as error:
        raise DuplicatePurposeError(f"cannot parse source file {path}: {error}") from error
    return source, tree


def _iter_function_nodes(
    statements: Sequence[ast.stmt],
    parent_parts: Tuple[str, ...],
    class_name: Optional[str],
    module: str,
) -> Iterable[Tuple[ast.FunctionDef | ast.AsyncFunctionDef, str, Optional[str]]]:
    """Yield every function definition in a statement block with its qualified name and enclosing class.

    Nested functions keep their dotted qualified name without a class, methods carry their fully
    qualified class name, and control-flow bodies are traversed so definitions inside branches
    are still found.
    """
    for statement in statements:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qualname = ".".join(parent_parts + (statement.name,))
            yield statement, qualname, class_name
            yield from _iter_function_nodes(statement.body, parent_parts + (statement.name,), None, module)
        elif isinstance(statement, ast.ClassDef):
            class_qualname = ".".join(parent_parts + (statement.name,))
            full_class_name = f"{module}.{class_qualname}"
            yield from _iter_function_nodes(statement.body, parent_parts + (statement.name,), full_class_name, module)
        else:
            for field_name in ("body", "orelse", "finalbody"):
                child = getattr(statement, field_name, None)
                if isinstance(child, list) and all(isinstance(item, ast.stmt) for item in child):
                    yield from _iter_function_nodes(child, parent_parts, class_name, module)
            handlers = getattr(statement, "handlers", None)
            if isinstance(handlers, list):
                for handler in handlers:
                    yield from _iter_function_nodes(handler.body, parent_parts, class_name, module)
            cases = getattr(statement, "cases", None)
            if isinstance(cases, list):
                for case in cases:
                    yield from _iter_function_nodes(case.body, parent_parts, class_name, module)


@dataclass
class _ClassInfo:
    """A class definition used to resolve inheritance between methods.

    ``raw_bases`` holds the dotted base names as written, while ``resolved_bases`` holds the
    canonical module-qualified ids found through imports and unique simple-name matching.
    """

    class_id: str
    module: str
    simple_name: str
    raw_bases: Tuple[str, ...]
    resolved_bases: List[str]


def _collect_import_aliases(tree: ast.Module, module: str, is_package: bool) -> Dict[str, str]:
    """Map module-level import aliases to the absolute dotted name they refer to.

    Only module-level imports (including those inside module-level ``if``/``try`` blocks, not
    inside functions or classes) are collected so function-local imports cannot shadow module-level
    base classes.
    """
    aliases: Dict[str, str] = {}

    def walk_statements(statements: Sequence[ast.stmt]) -> None:
        for node in statements:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        aliases[alias.asname] = alias.name
                    else:
                        head = alias.name.split(".")[0]
                        aliases[head] = head
            elif isinstance(node, ast.ImportFrom):
                target = _resolve_import_module(node, module, is_package)
                if not target:
                    continue
                for alias in node.names:
                    if alias.name != "*":
                        aliases[alias.asname or alias.name] = f"{target}.{alias.name}"
            elif not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for field_name in ("body", "orelse", "finalbody"):
                    child = getattr(node, field_name, None)
                    if isinstance(child, list) and all(isinstance(item, ast.stmt) for item in child):
                        walk_statements(child)
                handlers = getattr(node, "handlers", None)
                if isinstance(handlers, list):
                    for handler in handlers:
                        walk_statements(handler.body)

    walk_statements(tree.body)
    return aliases


def _resolve_import_module(node: ast.ImportFrom, module: str, is_package: bool) -> str:
    """Return the absolute module named by a from-import statement.

    Level zero imports are already absolute; relative imports climb from the current module or
    package path according to the import level.
    """
    if node.level == 0:
        return node.module or ""
    parts = module.split(".") if is_package else module.split(".")[:-1]
    climb = node.level - 1
    if climb > len(parts):
        return ""
    prefix = parts[: len(parts) - climb] if climb else parts
    if node.module:
        prefix = prefix + node.module.split(".")
    return ".".join(prefix)


def _iter_class_nodes(tree: ast.Module) -> Iterable[Tuple[ast.ClassDef, str]]:
    """Yield every class definition with its module-qualified name.

    Classes nested inside classes or functions are included so inheritance resolution sees the
    same set of definitions that function extraction traverses.
    """

    def walk(node: ast.AST, parent_parts: Tuple[str, ...]) -> Iterable[Tuple[ast.ClassDef, str]]:
        """Recursively visit child nodes while accumulating the enclosing class or function names."""
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                qualname = ".".join(parent_parts + (child.name,))
                yield child, qualname
                yield from walk(child, parent_parts + (child.name,))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield from walk(child, parent_parts + (child.name,))
            else:
                yield from walk(child, parent_parts)

    yield from walk(tree, ())


def _dotted_expression(node: ast.expr) -> str:
    """Return an attribute/name expression as a dotted string (unwrapping generic subscripts)."""
    if isinstance(node, ast.Subscript):
        return _dotted_expression(node.value)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        left = _dotted_expression(node.value)
        return f"{left}.{node.attr}" if left else ""
    return ""


def _build_class_ancestors(
    trees: Dict[Path, Tuple[str, ast.Module]], root: Path, package: str = ExtractionDefaults.PACKAGE
) -> Dict[str, Tuple[str, ...]]:
    """Resolve every class's ancestor ids from the parsed files of the package.

    Each class base is canonicalised through the defining module's import aliases, a local
    class mapping or a unique simple-name match, then walked transitively to collect all ancestor
    class ids. The returned mapping lists each class id's sorted ancestors and lets the candidate
    stage drop a method and the base method it overrides.

    Args:
        trees: Mapping from source path to its source text and parsed module tree.
        root: Repository root that contains the scanned package.
        package: Package directory name used to build module-qualified class ids.

    Returns:
        Mapping from class id to its sorted tuple of ancestor class ids.
    """
    classes: Dict[str, _ClassInfo] = {}
    aliases_by_module: Dict[str, Dict[str, str]] = {}
    module_local_classes: Dict[str, Dict[str, str]] = defaultdict(dict)
    for path, (_source, tree) in trees.items():
        relative = path.relative_to(root / package)
        package_module, is_package = _module_name(relative)
        module = f"{package}.{package_module}" if package_module else package
        aliases_by_module[module] = _collect_import_aliases(tree, module, is_package)
        for class_node, qualname in _iter_class_nodes(tree):
            class_id = f"{module}.{qualname}"
            raw_bases = tuple(filter(None, (_dotted_expression(base) for base in class_node.bases)))
            classes[class_id] = _ClassInfo(class_id, module, class_node.name, raw_bases, [])
            module_local_classes[module][class_node.name] = class_id
            module_local_classes[module][qualname] = class_id
    by_exact = set(classes)
    by_simple: Dict[str, List[str]] = defaultdict(list)
    for class_id, info in classes.items():
        by_simple[info.simple_name].append(class_id)

    def canonicalise(raw: str, module: str) -> Optional[str]:
        """Resolve a raw base expression in a module context to one known class id, or None."""
        if raw in by_exact:
            return raw
        local = module_local_classes.get(module, {}).get(raw)
        if local:
            return local
        first, separator, rest = raw.partition(".")
        alias = aliases_by_module.get(module, {}).get(first)
        if alias is not None:
            candidate = f"{alias}.{rest}" if separator else alias
            if candidate in by_exact:
                return candidate
            if not (candidate == package or candidate.startswith(f"{package}.")):
                return None
            raw = candidate
        simple_name = raw.rsplit(".", 1)[-1]
        candidates = by_simple.get(simple_name, [])
        if len(candidates) == 1:
            return candidates[0]
        return None

    for info in classes.values():
        for raw_base in info.raw_bases:
            resolved = canonicalise(raw_base, info.module)
            if resolved and resolved != info.class_id and resolved not in info.resolved_bases:
                info.resolved_bases.append(resolved)

    def ancestors_of(class_id: str, seen: Optional[Set[str]] = None) -> Set[str]:
        """Collect all transitive ancestor ids of one class, guarding against cycles."""
        seen = set() if seen is None else seen
        for base in classes[class_id].resolved_bases:
            if base in seen:
                continue
            seen.add(base)
            if base in classes:
                ancestors_of(base, seen)
        return seen

    return {class_id: tuple(sorted(ancestors_of(class_id))) for class_id in classes}


def _record_identity(record: FunctionPurpose) -> Tuple[str, int, str, str]:
    """Return the deterministic sort key of a function record."""
    return (record.path, record.line, record.qualname, record.module)


def extract_purposes(root: Path, package: str = ExtractionDefaults.PACKAGE) -> Tuple[List[FunctionPurpose], ExtractionSummary]:
    """Extract every documented function under a package with its purpose and body hash.

    Every Python file under the package is parsed; undocumented functions are counted and
    omitted, while functions matching a skip rule are emitted with their reason so they remain
    inspectable and the candidate stage can filter them. Read or syntax errors raise instead of
    silently excluding a file from the scan.

    Args:
        root: Repository root that contains the package directory.
        package: Package directory name to scan, defaulting to ``hisim``.

    Returns:
        A tuple of the sorted function records and the extraction summary counts.

    Raises:
        DuplicatePurposeError: If any source file cannot be read or parsed.
    """
    root = root.resolve()
    files = _source_files(root, package)
    parsed: Dict[Path, Tuple[str, ast.Module]] = {}
    for path in files:
        parsed[path] = _parse_source(path)
    ancestors = _build_class_ancestors(parsed, root, package)
    records: List[FunctionPurpose] = []
    skipped_by_rule: Dict[str, int] = defaultdict(int)
    function_count = 0
    without_docstring = 0
    package_root = root / package
    for path, (source, tree) in parsed.items():
        relative_path = path.relative_to(root).as_posix()
        relative_package_path = path.relative_to(package_root)
        package_module, _is_package = _module_name(relative_package_path)
        module = f"{package}.{package_module}" if package_module else package
        source_lines = source.splitlines()
        for node, qualname, class_name in _iter_function_nodes(tree.body, (), None, module):
            function_count += 1
            reason = skip_reason(node)
            docstring = ast.get_docstring(node, clean=True)
            purpose = PurposeText.first_sentence(docstring)
            if purpose is None:
                without_docstring += 1
                continue
            if reason is not None:
                skipped_by_rule[reason] += 1
            signature, parameter_count, return_annotation = function_signature(node)
            start = min((decorator.lineno for decorator in node.decorator_list), default=node.lineno)
            end = node.end_lineno or node.lineno
            segment = "\n".join(source_lines[start - 1 : end])
            records.append(
                FunctionPurpose(
                    path=relative_path,
                    module=module,
                    qualname=qualname,
                    line=node.lineno,
                    signature=signature,
                    purpose=purpose,
                    code_lines=count_code_lines(node, source_lines),
                    body_hash=normalised_body_hash(node),
                    source=segment,
                    class_name=class_name,
                    class_ancestors=ancestors.get(class_name, ()) if class_name else (),
                    parameter_count=parameter_count,
                    return_annotation=return_annotation,
                    skip_reason=reason,
                )
            )
    records.sort(key=_record_identity)
    summary = ExtractionSummary(
        files=len(parsed),
        functions=function_count,
        extracted=len(records),
        without_docstring=without_docstring,
        skipped_by_rule=dict(sorted(skipped_by_rule.items())),
    )
    return records, summary
