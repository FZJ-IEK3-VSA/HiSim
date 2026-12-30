"""A module under ``hisim/subcomponents`` imports only what a subcomponent may depend on.

A subcomponent is a plain class that models part of a device's behaviour; a component builds it and calls it
(``system_docs/component_design_principles.md``, section C). So that any component can use it, a subcomponent must
not depend on the component runtime, another component, the simulator or anything above them. A module under
``hisim/subcomponents/`` may import only:

* the standard library and numpy;
* ``hisim.config``, ``hisim.hydronics``, ``hisim.loadtypes`` and ``hisim.units``, and their modules;
* other modules of ``hisim.subcomponents``.

Two checks hold this rule:

* a static one, which parses every ``hisim/subcomponents/**/*.py`` with ``ast`` and flags every ``import`` and
  ``from ... import`` that names anything else, wherever it stands (a function-local import counts like a
  top-of-file one) and however it is spelled (a relative import is resolved against the file's package first);
* a dynamic one, which imports every subcomponent module in a fresh interpreter and checks that none of the layers
  above was loaded, which also catches an import through ``importlib``.

Three more checks hold the place of a subcomponent: every module of the package has users in two components (with files
of one component folder counted as one component), no non-component file or folder (other than ``shared``) lies loose
directly in ``hisim/components/``, and a subcomponent in a file of its own beside its component imports no component
and none of the layers above.
"""

import ast
import importlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

import pytest

from hisim.subcomponents.base import Subcomponent
from scripts.module_graph import ImportCollector, ImportKind, ImportStatement
from tests.component_sweep import ComponentSweep

pytestmark = pytest.mark.base


@dataclass(frozen=True)
class SubcomponentImport:
    """One import in a subcomponent module of a module a subcomponent may not depend on.

    For example, ``from hisim.component import SingleTimeStepValues`` on line 3 of ``hisim/subcomponents/pumps.py``
    is ``SubcomponentImport("hisim/subcomponents/pumps.py", 3, "hisim.component")``.

    Args:
        path: The file, relative to the repository root.
        line: The line of the import statement.
        module: The imported module, resolved to its absolute dotted name.
    """

    path: str
    line: int
    module: str

    def describe(self) -> str:
        """Return the failure line of this import: the file, the line and the module.

        Returns:
            For example ``"hisim/subcomponents/pumps.py:3 imports hisim.component"``.
        """
        return f"{self.path}:{self.line} imports {self.module}"


class SubcomponentLayering:
    """The rule's constants and the scanner that checks one source text against them.

    The scanner resolves each import statement to the modules it loads and compares each with the allowed set:
    a standard-library module, numpy, or a module at or below one of :attr:`ALLOWED_HISIM_PACKAGES`. For example,
    ``from hisim.config import ConfigBase`` and ``import numpy as np`` pass, ``from hisim import component`` and
    ``import pandas`` are flagged.
    """

    #: The repository root and the package whose modules are checked.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    PACKAGE: ClassVar[str] = "hisim.subcomponents"

    #: The folder of the components: each file or folder in it is one component.
    COMPONENTS: ClassVar[Path] = Path("hisim/components")

    #: The HiSim modules a subcomponent may import, each with every module below it.
    ALLOWED_HISIM_PACKAGES: ClassVar[Tuple[str, ...]] = (
        "hisim.config",
        "hisim.hydronics",
        "hisim.loadtypes",
        "hisim.units",
        "hisim.subcomponents",
    )

    #: The third-party packages a subcomponent may import.
    ALLOWED_THIRD_PARTY: ClassVar[Tuple[str, ...]] = ("numpy",)

    #: The top-level package of HiSim: ``from hisim import x`` loads the module ``hisim.x``.
    ROOT_PACKAGE: ClassVar[str] = "hisim"

    #: The layers above the subcomponents that the dynamic check expects to stay unloaded.
    LAYERS_ABOVE: ClassVar[Tuple[str, ...]] = (
        "hisim.component",
        "hisim.components",
        "hisim.simulator",
        "hisim.postprocessing",
        "hisim.energy_system",
        "hisim.renovisor",
    )

    #: What a failure says about the rule.
    RULE: ClassVar[str] = (
        "A module under hisim/subcomponents may import only the standard library, numpy, hisim.config, "
        "hisim.hydronics, hisim.loadtypes, hisim.units and other subcomponent modules "
        "(system_docs/component_design_principles.md, section C). Pass what the subcomponent needs as plain values."
    )

    @classmethod
    def source_files(cls) -> List[Path]:
        """Return every ``.py`` file under ``hisim/subcomponents/``, sorted.

        Returns:
            The absolute paths of the package's source files, the marker module among them.
        """
        return sorted((cls.ROOT / Path(*cls.PACKAGE.split("."))).rglob("*.py"))

    @classmethod
    def module_name(cls, relative_path: Path) -> str:
        """Return the dotted module name of a source file.

        For example, ``hisim/subcomponents/base.py`` is ``hisim.subcomponents.base``, and a package's
        ``__init__.py`` is the package itself.

        Args:
            relative_path: The file's path relative to the repository root.

        Returns:
            The dotted module name.
        """
        parts = list(relative_path.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        return ".".join(parts)

    @classmethod
    def module_package(cls, relative_path: Path) -> List[str]:
        """Return the dotted package of a file, as parts.

        For example, ``hisim/subcomponents/pumps.py`` gives ``["hisim", "subcomponents"]``. A package's
        ``__init__.py`` belongs to the package itself, like any other module in it, which is how Python resolves
        its relative imports.

        Args:
            relative_path: The file's path relative to the repository root.

        Returns:
            The package's name parts.
        """
        return list(relative_path.with_suffix("").parts[:-1])

    @classmethod
    def imported_modules(cls, node: ast.AST, package: List[str]) -> List[str]:
        """Return the absolute names of the modules one import statement loads.

        ``import a.b`` loads ``a.b``. ``from a import b`` loads ``a``, and for ``from hisim import b`` that is the
        module ``hisim.b``, since the root package holds nothing a subcomponent could use but its modules. A
        relative import is resolved against ``package`` first. For example, ``from .. import component`` in
        ``hisim/subcomponents/pumps.py`` loads ``hisim.component``.

        Args:
            node: Any syntax node; only ``Import`` and ``ImportFrom`` yield names.
            package: The dotted package of the file, as parts.

        Returns:
            The module names, or an empty list for any other node.
        """
        if isinstance(node, ast.Import):
            return [alias.name for alias in node.names]
        if not isinstance(node, ast.ImportFrom):
            return []
        base: Optional[str] = node.module
        if node.level:
            parts = package[: len(package) - (node.level - 1)] if node.level > 1 else list(package)
            base = ".".join(parts + ([node.module] if node.module else []))
        if not base:
            return []
        if base == cls.ROOT_PACKAGE:
            return [f"{base}.{alias.name}" for alias in node.names]
        return [base]

    @classmethod
    def is_allowed(cls, module: str) -> bool:
        """Return whether a subcomponent may import a module.

        For example, ``math``, ``numpy.typing`` and ``hisim.config.laws`` are allowed; ``pandas``, ``hisim`` and
        ``hisim.component`` are not.

        Args:
            module: The absolute dotted module name.

        Returns:
            True for a standard-library module, an allowed third-party package or an allowed HiSim module.
        """
        top_level = module.split(".", maxsplit=1)[0]
        if top_level in cls.ALLOWED_THIRD_PARTY:
            return True
        if top_level == cls.ROOT_PACKAGE:
            return any(module == allowed or module.startswith(allowed + ".") for allowed in cls.ALLOWED_HISIM_PACKAGES)
        return top_level in sys.stdlib_module_names

    @classmethod
    def scan(cls, source: str, relative_path: Path) -> List[SubcomponentImport]:
        """Return every import of a module a subcomponent may not depend on, in one source text.

        Args:
            source: The file's text.
            relative_path: The file's path relative to the repository root, for its package and the message.

        Returns:
            One entry per offending statement, naming the first forbidden module it loads, sorted by line.
        """
        package = cls.module_package(relative_path)
        found: List[SubcomponentImport] = []
        for node in ast.walk(ast.parse(source, filename=str(relative_path))):
            forbidden = [module for module in cls.imported_modules(node, package) if not cls.is_allowed(module)]
            if forbidden:
                found.append(SubcomponentImport(str(relative_path), getattr(node, "lineno", 0), forbidden[0]))
        return sorted(found, key=lambda item: (item.path, item.line))


@dataclass(frozen=True)
class SubcomponentUse:
    """Which component modules use a subcomponent, and what a part beside its component imports.

    A user is a module that defines a component, because a device with its controller in one file is one place for a
    part. A file without a component is no user itself; it counts for the components that import it. For example,
    ``solar_collector_node.py`` imports the pumps, and that makes ``solar_thermal_system.py`` their user.

    Args:
        statements: The imports of the package's modules.
        component_modules: The modules that define a component.
    """

    statements: Tuple[ImportStatement, ...]
    component_modules: FrozenSet[str]

    #: The imports that load a module at run time; one that only the type checker reads is no use.
    LOADING_KINDS: ClassVar[FrozenSet[ImportKind]] = frozenset({ImportKind.STATIC, ImportKind.LAZY, ImportKind.IMPORTLIB})

    #: The packages whose files without a component are followed to the components that import them.
    FOLLOWED_PACKAGES: ClassVar[Tuple[str, ...]] = ("hisim.components", "hisim.subcomponents")

    @classmethod
    def of_repository(cls) -> "SubcomponentUse":
        """Return the use in this repository: the imports of every module of ``hisim`` and its component modules."""
        statements = ImportCollector.collect_package(SubcomponentLayering.ROOT, SubcomponentLayering.ROOT_PACKAGE, ())
        return cls(tuple(statements), frozenset(found.__module__ for found in ComponentSweep.component_classes()))

    @staticmethod
    def is_in(module: str, packages: Sequence[str]) -> bool:
        """Return whether a module is one of the packages or below one; ``hisim.components.weather`` is in ``hisim.components``."""
        return any(module == package or module.startswith(package + ".") for package in packages)

    def users_of(self, module: str) -> List[str]:
        """Return the component modules that use a module, directly or through files without a component, sorted.

        Args:
            module: The dotted name of a module, such as ``hisim.subcomponents.pumps``.
        """
        users: Set[str] = set()
        seen = {module}
        pending = [module]
        while pending:
            imported = pending.pop()
            importers = {item.importer for item in self.statements if item.imported == imported and item.kind in self.LOADING_KINDS}
            users |= importers & self.component_modules
            followed = {importer for importer in importers - self.component_modules - seen if self.is_in(importer, self.FOLLOWED_PACKAGES)}
            seen |= followed
            pending.extend(followed)
        return sorted(users)

    @staticmethod
    def component_owner(module: str) -> str:
        """Return the owning component (folder or single-file module) of a component module.

        A folder under ``hisim.components`` is one component, so ``hisim.components.generic_boiler.boiler`` and
        ``hisim.components.generic_boiler.burner`` both map to ``hisim.components.generic_boiler``, while a
        single-file component such as ``hisim.components.heating_curve`` stays as is.
        """
        parts = module.split(".")
        if len(parts) >= 3 and parts[0] == "hisim" and parts[1] == "components":
            return ".".join(parts[:3])
        return module

    def component_users_of(self, module: str) -> List[str]:
        """Return the distinct components (folders or single-file modules) that use a module, sorted."""
        return sorted({self.component_owner(user) for user in self.users_of(module)})

    #: Non-component packages directly under ``hisim/components/`` that are explicitly permitted.
    ALLOWED_NON_COMPONENT_PACKAGES: ClassVar[FrozenSet[str]] = frozenset({"hisim.components.shared"})

    def loose_parts(self, root: Path = SubcomponentLayering.ROOT) -> List[str]:
        """Return top-level files or folders directly in ``hisim/components/`` that define no component class, sorted."""
        components_dir = root / SubcomponentLayering.COMPONENTS
        component_owners = {self.component_owner(module) for module in self.component_modules}
        loose: List[str] = []
        for path in sorted(components_dir.iterdir()):
            if path.is_file() and path.suffix == ".py" and path.name != "__init__.py":
                module = SubcomponentLayering.module_name(path.relative_to(root))
                if module not in self.component_modules:
                    loose.append(module)
            elif path.is_dir() and path.name != "__pycache__" and any(path.rglob("*.py")):
                package = SubcomponentLayering.module_name(path.relative_to(root))
                if package not in component_owners and package not in self.ALLOWED_NON_COMPONENT_PACKAGES:
                    loose.append(package)
        return sorted(loose)

    def forbidden_imports_of(self, part: str) -> List[str]:
        """Return the imports a file of parts beside its component may not have, sorted.

        These are the modules that define a component, the package facades of component folders, and the layers
        above the subcomponents. Other files of ``hisim.components`` are allowed: a part may use another part.

        Args:
            part: The dotted name of the file, such as ``hisim.components.heat_distribution_system.pipe_water_node``.
        """
        layers = [layer for layer in SubcomponentLayering.LAYERS_ABOVE if layer != "hisim.components"]
        component_targets = self.component_modules | {self.component_owner(module) for module in self.component_modules}
        imported = {item.imported for item in self.statements if item.importer == part}
        return sorted(module for module in imported if module in component_targets or self.is_in(module, layers))


class TestSubcomponentsImportOnlyTheirLayer:
    """The static check over every subcomponent module, and checks that the scanner sees what it must."""

    def test_no_subcomponent_module_imports_a_forbidden_module(self) -> None:
        """Every file under hisim/subcomponents imports only the allowed modules.

        Fails when a subcomponent module imports the component runtime, a component, the simulator or any other
        module outside the allowed set, so the subcomponent could no longer be used by any component.
        """
        files = SubcomponentLayering.source_files()
        assert any(path.name == "base.py" for path in files), "the walk did not find hisim/subcomponents/base.py"
        violations = [
            item
            for path in files
            for item in SubcomponentLayering.scan(path.read_text(encoding="utf-8"), path.relative_to(SubcomponentLayering.ROOT))
        ]
        assert not violations, SubcomponentLayering.RULE + "\n" + "\n".join(item.describe() for item in violations)

    @pytest.mark.parametrize(
        "statement, module",
        [
            ("import hisim.component", "hisim.component"),
            ("from hisim.component import SingleTimeStepValues", "hisim.component"),
            ("from hisim import component", "hisim.component"),
            ("from hisim import hydronics, log", "hisim.log"),
            ("import hisim", "hisim"),
            ("from hisim.components.generic_boiler import GenericBoiler", "hisim.components.generic_boiler"),
            ("from .. import simulator", "hisim.simulator"),
            ("from ..energy_system import model", "hisim.energy_system"),
            ("import pandas as pd", "pandas"),
            ("def later():\n    from hisim.postprocessing import kpi_computation", "hisim.postprocessing"),
        ],
    )
    def test_the_scanner_flags_every_spelling(self, statement: str, module: str) -> None:
        """Absolute, relative, aliased and function-local imports of a forbidden module are flagged, with its name.

        Fails when the scanner misses a spelling, so the static check would let a forbidden import through.
        """
        found = SubcomponentLayering.scan(statement + "\n", Path("hisim/subcomponents/example.py"))
        assert [item.module for item in found] == [module]
        assert found[0].describe().startswith("hisim/subcomponents/example.py:")

    @pytest.mark.parametrize(
        "statement",
        [
            "import math",
            "from dataclasses import dataclass",
            "from typing import ClassVar, NamedTuple",
            "from __future__ import annotations",
            "import numpy as np",
            "from hisim import hydronics, loadtypes, units",
            "from hisim.config import ConfigBase",
            "from hisim.config.laws import SizingLaw",
            "from hisim.subcomponents.base import Subcomponent",
            "from . import base",
            "from .base import Subcomponent",
        ],
    )
    def test_the_scanner_lets_the_allowed_modules_through(self, statement: str) -> None:
        """The standard library, numpy, the allowed HiSim modules and sibling subcomponents are not flagged.

        Fails when the scanner refuses an allowed import, so a correct subcomponent module would fail the check.
        """
        assert not SubcomponentLayering.scan(statement + "\n", Path("hisim/subcomponents/example.py"))


@pytest.fixture(scope="module", name="use")
def fixture_use() -> SubcomponentUse:
    """The use in the repository, read once for the tests of this file."""
    return SubcomponentUse.of_repository()


class TestTheUsersOfTheSubcomponents:
    """The package holds only what two component modules use, and a part beside its component stays free of components."""

    #: Made-up component modules, and a file of a boiler's parts that holds no component.
    BOILER: ClassVar[str] = "hisim.components.boiler"
    HEATER: ClassVar[str] = "hisim.components.heater"
    PARTS: ClassVar[str] = "hisim.components.boiler_parts"
    PUMPS: ClassVar[str] = "hisim.subcomponents.pumps"

    @classmethod
    def made_up_use(cls, sources: Mapping[str, str]) -> SubcomponentUse:
        """Return the use in a made-up package, given the source text of some of its modules by name."""
        known = frozenset({cls.BOILER, cls.HEATER, cls.PARTS, cls.PUMPS, "hisim.component", "hisim.simulator", "hisim.subcomponents", *sources})
        statements = [item for module, source in sources.items() for item in ImportCollector.collect(source, module, False, known)]
        return SubcomponentUse(tuple(statements), frozenset({cls.BOILER, cls.HEATER}))

    def test_every_module_of_the_package_has_two_users(self, use: SubcomponentUse) -> None:
        """Catches a part of one device kept among the shared ones, away from the component that uses it."""
        modules = [SubcomponentLayering.module_name(path.relative_to(SubcomponentLayering.ROOT)) for path in SubcomponentLayering.source_files()]
        users = {module: use.component_users_of(module) for module in modules if module not in (SubcomponentLayering.PACKAGE, Subcomponent.__module__)}
        assert users, "the scan found no subcomponent module"
        lonely = {module: found for module, found in users.items() if len(found) < 2}
        assert not lonely, f"Move each of these into the folder of the component that uses it (component_design_principles.md, section C): {lonely}"

    def test_no_loose_part_lies_directly_in_hisim_components(self, use: SubcomponentUse) -> None:
        """Catches a non-component module left loose directly in ``hisim/components/`` regardless of user count."""
        loose = use.loose_parts()
        assert not loose, (
            "Move each loose part into its component's folder or into hisim/subcomponents/ "
            f"(component_design_principles.md, section C): {loose}"
        )

    def test_no_part_beside_its_component_imports_a_component(self, use: SubcomponentUse) -> None:
        """Catches a part in a file of its own that depends on a component, so that no second component could use it."""
        parts = {found.__module__ for found in ComponentSweep.classes_defined_in_components(Subcomponent)} - use.component_modules
        assert "hisim.components.heat_distribution_system.pipe_water_node" in parts, "the scan did not find the parts beside their components"
        forbidden = {part: imported for part in sorted(parts) if (imported := use.forbidden_imports_of(part))}
        assert not forbidden, f"Pass these parts plain values instead of importing a component: {forbidden}"

    def test_the_repository_is_read(self, use: SubcomponentUse) -> None:
        """Catches a file of parts taken for a component, and a known user that is not found."""
        assert "hisim.components.generic_boiler.boiler" in use.component_modules
        assert "hisim.components.generic_boiler.burner" not in use.component_modules
        assert use.users_of("hisim.components.generic_boiler.burner") == ["hisim.components.generic_boiler.boiler"]

    def test_a_package_holds_itself_and_what_is_below_it(self) -> None:
        """Catches ``hisim.components`` taken for a module of ``hisim.component`` because the names begin alike."""
        assert SubcomponentUse.is_in("hisim.component", ["hisim.component"])
        assert SubcomponentUse.is_in("hisim.components.heater", ["hisim.simulator", "hisim.components"])
        assert not SubcomponentUse.is_in("hisim.components", ["hisim.component"])

    @pytest.mark.parametrize(
        "statement",
        [
            "from hisim.subcomponents.pumps import Pump",
            "from hisim.subcomponents import pumps",
            "import hisim.subcomponents.pumps as pumps",
            "from ..subcomponents.pumps import Pump",
            "from ..subcomponents import pumps",
            "def later():\n    from hisim.subcomponents.pumps import Pump",
        ],
    )
    def test_every_spelling_makes_a_user(self, statement: str) -> None:
        """Catches a user that is overlooked because of the way it writes the import."""
        assert self.made_up_use({self.BOILER: statement}).users_of(self.PUMPS) == [self.BOILER]

    def test_components_are_counted_and_not_files(self) -> None:
        """Catches a component counted twice for its file of parts, and a part's use not counted for its component."""
        with_parts = {self.PARTS: "from hisim.subcomponents.pumps import Pump", self.BOILER: "from hisim.components.boiler_parts import Circuit"}
        both_import = {**with_parts, self.BOILER: "from hisim.components.boiler_parts import Circuit\nfrom hisim.subcomponents.pumps import Pump"}
        shared_parts = {**with_parts, self.HEATER: "from hisim.components.boiler_parts import Circuit"}
        assert self.made_up_use(with_parts).users_of(self.PUMPS) == [self.BOILER]
        assert self.made_up_use(both_import).users_of(self.PUMPS) == [self.BOILER]
        assert self.made_up_use(shared_parts).users_of(self.PUMPS) == [self.BOILER, self.HEATER]

    @pytest.mark.parametrize(
        "sources",
        [
            {},
            {"hisim.components.boiler": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from hisim.subcomponents.pumps import Pump"},
            {"hisim.components.boiler_parts": "from hisim.subcomponents.pumps import Pump"},
            {"hisim.simulator": "from hisim.subcomponents.pumps import Pump"},
            {"hisim.components.boiler": "from hisim.components.heater import Heater"},
        ],
        ids=["nothing", "type-only", "parts no component uses", "outside the components", "another module"],
    )
    def test_what_makes_no_user(self, sources: Mapping[str, str]) -> None:
        """Catches a use counted where no component runs the subcomponent."""
        assert self.made_up_use(sources).users_of(self.PUMPS) == []

    @pytest.mark.parametrize(
        "statement, forbidden",
        [
            ("from hisim.component import SingleTimeStepValues", ["hisim.component"]),
            ("from hisim import simulator", ["hisim.simulator"]),
            ("from .heater import Heater", ["hisim.components.heater"]),
            ("import math\nfrom hisim.subcomponents.pumps import Pump", []),
        ],
    )
    def test_the_forbidden_imports_of_a_part(self, statement: str, forbidden: List[str]) -> None:
        """Catches a forbidden import of a part that is let through, and an allowed one that is refused."""
        assert self.made_up_use({self.PARTS: statement}).forbidden_imports_of(self.PARTS) == forbidden

    def test_part_importing_component_through_folder_facade_is_forbidden(self) -> None:
        """Catches a part beside its component bypassing the guard by importing the folder facade."""
        known = frozenset(
            {
                "hisim.components.hds",
                "hisim.components.hds.hds",
                "hisim.components.hds.pipe",
                "hisim.components.hds.helper",
            }
        )
        facade_statements = ImportCollector.collect(
            "from hisim.components.hds import HeatDistribution\n",
            "hisim.components.hds.pipe",
            False,
            known,
        )
        sibling_statements = ImportCollector.collect(
            "from .helper import Helper\n",
            "hisim.components.hds.pipe",
            False,
            known,
        )
        component_modules = frozenset({"hisim.components.hds.hds"})
        assert SubcomponentUse(tuple(facade_statements), component_modules).forbidden_imports_of("hisim.components.hds.pipe") == ["hisim.components.hds"]
        assert SubcomponentUse(tuple(sibling_statements), component_modules).forbidden_imports_of("hisim.components.hds.pipe") == []

    def test_two_files_in_one_component_folder_count_as_one_user(self) -> None:
        """Catches folder-level user grouping regressing to per-file counting."""
        sources = {
            "hisim.components.boiler.boiler": "from hisim.subcomponents.pumps import Pump",
            "hisim.components.boiler.controller": "from hisim.subcomponents.pumps import Pump",
            "hisim.components.heater": "from hisim.subcomponents.pumps import Pump",
        }
        known = frozenset({self.PUMPS, *sources})
        statements = [item for module, source in sources.items() for item in ImportCollector.collect(source, module, False, known)]
        use = SubcomponentUse(tuple(statements), frozenset(sources))
        assert use.component_users_of(self.PUMPS) == ["hisim.components.boiler", "hisim.components.heater"]
        single_folder = SubcomponentUse(
            tuple(item for item in statements if item.importer.startswith("hisim.components.boiler.")),
            frozenset({"hisim.components.boiler.boiler", "hisim.components.boiler.controller"}),
        )
        assert single_folder.component_users_of(self.PUMPS) == ["hisim.components.boiler"]

    def test_loose_parts_finds_non_component_files_and_accepts_component_modules(self, tmp_path: Path) -> None:
        """Positive control: loose_parts flags loose files and non-component folders while accepting components and shared."""
        components_dir = tmp_path / SubcomponentLayering.COMPONENTS
        components_dir.mkdir(parents=True)
        (components_dir / "__init__.py").write_text("", encoding="utf-8")
        (components_dir / "custom_boiler.py").write_text("class CustomBoiler(GenericBoiler): pass\n", encoding="utf-8")
        (components_dir / "shared_helper.py").write_text("def helper(): return 1\n", encoding="utf-8")
        (components_dir / "shared").mkdir()
        (components_dir / "shared" / "__init__.py").write_text("", encoding="utf-8")
        (components_dir / "helpers").mkdir()
        (components_dir / "helpers" / "util.py").write_text("def util(): return 2\n", encoding="utf-8")
        (components_dir / "my_boiler").mkdir()
        (components_dir / "my_boiler" / "boiler.py").write_text("class MyBoiler: pass\n", encoding="utf-8")
        use = SubcomponentUse((), frozenset({"hisim.components.custom_boiler", "hisim.components.my_boiler.boiler"}))
        assert use.loose_parts(root=tmp_path) == ["hisim.components.helpers", "hisim.components.shared_helper"]


@pytest.mark.parametrize(
    "leaf_module",
    [
        "hisim.components.advanced_battery_bslib.parameters",
        "hisim.components.air_conditioner.rating",
        "hisim.components.air_conditioner.refrigerant_cycle",
        "hisim.components.heat_distribution_system.pipe_water_node",
        "hisim.components.solar_thermal_system.solar_collector_node",
    ],
)
def test_importing_leaf_part_in_component_folder_does_not_load_component_layer(leaf_module: str) -> None:
    """Importing a leaf part of a component folder keeps ``hisim.component`` unloaded thanks to lazy facades."""
    program = f"import importlib, sys\nimportlib.import_module({leaf_module!r})\nprint('\\n'.join(sorted(sys.modules)))"
    finished = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=False, cwd=SubcomponentLayering.ROOT)
    assert finished.returncode == 0, f"importing {leaf_module} failed: {finished.stderr}"
    loaded = finished.stdout.split()
    assert leaf_module in loaded
    assert "hisim.component" not in loaded, f"importing {leaf_module} loaded hisim.component"


@pytest.mark.parametrize(
    "package_name",
    [
        "hisim.components.advanced_battery_bslib",
        "hisim.components.air_conditioner",
        "hisim.components.generic_car",
        "hisim.components.heat_distribution_system",
        "hisim.components.solar_thermal_system",
    ],
)
def test_lazy_component_package_resolves_its_exports_and_refuses_unknown_names(package_name: str) -> None:
    """Each listed lazy component package resolves every ``__all__`` name, refuses unknown names, and keeps typing out of ``dir()``."""
    package = importlib.import_module(package_name)
    published = getattr(package, "_MODULE_PER_NAME")  # noqa: B009  # inspect package export map without W0212
    assert set(package.__all__) == set(published)
    assert {"Any", "Dict", "List"}.isdisjoint(dir(package))
    for name, module_name in published.items():
        resolved = getattr(package, name)
        assert resolved is getattr(importlib.import_module(module_name), name), f"{package_name}.{name}"
    unknown = "no_such_exported_symbol"
    with pytest.raises(AttributeError, match=unknown):
        getattr(package, unknown)


def test_importing_every_subcomponent_loads_no_layer_above() -> None:
    """A fresh interpreter importing every subcomponent module has none of the layers above loaded afterwards.

    Catches what the static check cannot: a forbidden module reached through ``importlib`` or ``__import__``, or
    through an allowed module that itself started to import a layer above the subcomponents.
    """
    modules = [
        SubcomponentLayering.module_name(path.relative_to(SubcomponentLayering.ROOT)) for path in SubcomponentLayering.source_files()
    ]
    program = f"import sys\nfor name in {modules!r}:\n    __import__(name)\nprint('\\n'.join(sorted(sys.modules)))"
    finished = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, check=False, cwd=SubcomponentLayering.ROOT)
    assert finished.returncode == 0, f"importing {modules} failed: {finished.stderr}"
    loaded = [
        name
        for name in finished.stdout.split()
        if any(name == layer or name.startswith(layer + ".") for layer in SubcomponentLayering.LAYERS_ABOVE)
    ]
    assert not loaded, f"importing {modules} loaded {loaded}. {SubcomponentLayering.RULE}"
