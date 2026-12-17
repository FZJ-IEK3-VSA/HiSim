"""A probe that copies real producer modules into a test package a test may edit.

A cache-key test measures the fingerprint on the code that actually computes the artifact, not on a
toy module, so an edit to the copied source must move the key. The probe copies the requested modules
into a package of its own, which is also the root its import closure is computed against: the real
``hisim`` imports inside the copies are therefore recorded as outside names rather than followed.
When a producer imports another module that is itself part of its closure, that copy and the import
rewrite pointing the producer at it are passed together, so an edit to either copied module lands
inside the closure.
"""

import importlib
import pathlib
import sys
from types import ModuleType
from typing import ClassVar, Mapping, Optional

import pytest

from hisim.caching import Fingerprints, ImportClosure


class ProducerCopy:
    """A copy of one or more real modules in a package of its own, so a test may edit them.

    The copy lives under its own root package, which is also the root the closure is computed
    against, so the real ``hisim`` imports inside it are recorded as outside names rather than
    followed -- :meth:`code_fingerprint` hashes the copied sources alone.
    """

    #: The conventional module name the main producer is copied to.
    PRODUCER: ClassVar[str] = "producer"

    def __init__(
        self,
        directory: pathlib.Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        root: str,
        modules: Mapping[str, ModuleType],
        rewrites: Optional[Mapping[str, Mapping[str, str]]] = None,
    ) -> None:
        """Write the package and put it on the import path for the test's lifetime.

        Args:
            directory: the directory to write the package into.
            monkeypatch: used to extend ``sys.path``.
            root: the package name the copy lives under; unique per test.
            modules: the real modules to copy, keyed by the module name below the package root.
            rewrites: optional import rewrites per copied module name, as ``old -> new`` source
                replacements. Each old text must be present in the module's source.
        """
        self.root = root
        self.directory = directory / root
        self.directory.mkdir(parents=True)
        (self.directory / "__init__.py").write_text("", encoding="utf-8")
        rewrites = rewrites or {}
        for module_name, module in modules.items():
            source = pathlib.Path(module.__file__ or "").read_text(encoding="utf-8")
            for old, new in rewrites.get(module_name, {}).items():
                assert old in source, (
                    f"the copied {module_name} no longer contains {old!r} to rewrite; point the probe's "
                    "rewrite at the new import, or the copy would measure the real module instead of the "
                    "copied one"
                )
                source = source.replace(old, new)
            self.write(module_name, source)
        monkeypatch.syspath_prepend(str(directory))

    def write(self, module: str, source: str) -> None:
        """Write or overwrite one module of the package.

        Args:
            module: the module name below the root.
            source: its source.
        """
        (self.directory / f"{module}.py").write_text(source, encoding="utf-8")

    def source(self, module: str = PRODUCER) -> str:
        """Return one module's current source.

        Args:
            module: the module name below the root.

        Returns:
            str: the source.
        """
        return (self.directory / f"{module}.py").read_text(encoding="utf-8")

    def load(self, module: str = PRODUCER) -> ModuleType:
        """Import one module of the package freshly.

        Args:
            module: the module name below the root.

        Returns:
            ModuleType: the imported module.
        """
        for name in list(sys.modules):
            if name == self.root or name.startswith(self.root + "."):
                del sys.modules[name]
        importlib.invalidate_caches()
        return importlib.import_module(f"{self.root}.{module}")

    def code_fingerprint(self, module: str = PRODUCER) -> str:
        """Return the code fingerprint of a copied module as it stands on disk.

        Args:
            module: the module name below the root.

        Returns:
            str: the fingerprint.
        """
        return Fingerprints.code(ImportClosure.of(self.load(module), root_package=self.root))
