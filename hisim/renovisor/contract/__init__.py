"""The vendored copies of the RenoVisor contract that this HiSim speaks.

The contract lives in two repositories. From ``climatemedia/renovisor-api-contract``, which is
co-owned by the RenoVisor teams and holds only contract files at its root, come
``measures.yaml`` (the catalogue of renovation measures), ``materials.yaml`` (the material database
a ``material`` option names a row of), ``homeinventory.yaml`` (what a home inventory may state) and
``.github/scripts/resolve_inventory_measures.py``, the resolver that expands the inventory's one
reference to the catalogue into a self-contained document. The resolver is vendored byte for byte
under the name ``resolve_inventory_measures.py.vendored``: it is the contract's code, not HiSim's,
so no linter of this repository should read it, and it runs as a script
(``python resolve_inventory_measures.py.vendored ...``) whatever its name. From ``specs/`` of the
``renovisorissues`` project on jugit, where the shared specifications live since 2026-09-23, come
``calculation-request.schema.json`` (the wrapper schema of the request, schema version 2),
``calculation-request.mockup-1.yaml`` (the worked example every probe set anchors on) and
``measure-capabilities.openapi.yaml`` (the shape of the capability document the translator
generates). ``PINNED.yaml`` records the repository, the commit and the content hash every copy had
when it was taken.

One file is generated rather than copied: ``homeinventory.resolved.yaml``, which the vendored
resolver writes from the vendored ``homeinventory.yaml`` and ``measures.yaml`` when the copies are
refreshed. It is the document the request's ``home_inventory`` is validated against
(calculation-request.md §6 step 2), and ``tests/renovisor/test_contract.py`` runs the resolver's
``--check`` on it, so it cannot go stale.

The three contract hashes the request's ``contract`` block must state (calculation-request.md §3.2)
are the pinned SHA-256 of ``homeinventory.yaml``, ``measures.yaml`` and ``materials.yaml``
(:meth:`ContractFiles.contract_versions`): a release implements exactly the revision it vendors.

Why copies and not a dependency: the decision of 2026-09-15 (``roadmap/renovisor/challenges.md``,
Q28) was "vendored copy for now". Until that changes the copies are made safe by
:mod:`hisim.renovisor.contract.refresh`, which is the only sanctioned way to change these files,
and by ``tests/renovisor/test_contract.py``, which fails when a copy no longer matches the hash
``PINNED.yaml`` records -- so a hand edit of a vendored copy, or a refresh that forgot to update the
pin, is a failing build rather than silent drift.

The contract repository's ``openapi.yaml`` is not vendored (owner decision 2026-09-25,
hisim-4p3n): the request is not bound by it.

Reading the copies::

    from hisim.renovisor.contract import ContractFiles
    catalogue = ContractFiles.measures()               # parsed measures.yaml
    materials = ContractFiles.materials()              # parsed materials.yaml
    inventory = ContractFiles.resolved_inventory()     # parsed homeinventory.resolved.yaml
    versions = ContractFiles.contract_versions()       # {"home_inventory_version": "sha256:...", ...}
    schema = ContractFiles.request_schema()            # parsed calculation-request.schema.json
    mockup = ContractFiles.request_mockup()            # parsed calculation-request.mockup-1.yaml
    shape = ContractFiles.capabilities_schema()        # parsed measure-capabilities.openapi.yaml
    pin = ContractFiles.pinned()                       # parsed PINNED.yaml

Refreshing them from local clones of the two repositories. ``--specs`` is required and has no
default: it names the ``renovisorissues`` clone to refresh the three spec copies from (on the
machine the agents share, ``/home/renovisorissues/repo``), or is ``''`` to keep them and their
pins while only the contract repository is refreshed; ``--keep FILE`` holds one file at its pin::

    python -m hisim.renovisor.contract.refresh ~/renovisor-api-contract --specs /home/renovisorissues/repo
    python -m hisim.renovisor.contract.refresh ~/renovisor-api-contract --specs ''
"""

import copy
import json
from pathlib import Path
from typing import Any, ClassVar, Dict, Tuple, cast

import yaml


class ContractFiles:
    """Locates and parses the vendored contract files.

    Every accessor reads the file beside this module and returns the parsed document as plain
    dictionaries and lists, exactly as ``json.load`` or ``yaml.safe_load`` produces it. Every
    vendored file is cached once per file stamp (path, modification time and size), as
    :meth:`pinned` is; a refresh during a long session is therefore not hidden, and an old stamp
    is replaced rather than accumulated. Each call returns a deep copy, so a caller that changes
    what it receives cannot change what the next caller gets or the cached parse.
    """

    #: The directory holding the vendored copies: the directory of this module.
    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent

    #: File names of the vendored contract files, the generated inventory document and the pin record.
    MEASURES_FILENAME: ClassVar[str] = "measures.yaml"
    MATERIALS_FILENAME: ClassVar[str] = "materials.yaml"
    HOME_INVENTORY_FILENAME: ClassVar[str] = "homeinventory.yaml"
    RESOLVER_FILENAME: ClassVar[str] = "resolve_inventory_measures.py.vendored"
    RESOLVED_INVENTORY_FILENAME: ClassVar[str] = "homeinventory.resolved.yaml"
    REQUEST_SCHEMA_FILENAME: ClassVar[str] = "calculation-request.schema.json"
    REQUEST_MOCKUP_FILENAME: ClassVar[str] = "calculation-request.mockup-1.yaml"
    CAPABILITIES_SCHEMA_FILENAME: ClassVar[str] = "measure-capabilities.openapi.yaml"
    PINNED_FILENAME: ClassVar[str] = "PINNED.yaml"

    @classmethod
    def path(cls, filename: str) -> Path:
        """Return the absolute path of one vendored file by its file name.

        Args:
            filename: One of the ``*_FILENAME`` class attributes.

        Returns:
            The path inside the vendored contract directory. The file is not checked for
            existence here; the parsing accessors raise ``FileNotFoundError`` when it is missing.
        """
        return cls.DIRECTORY / filename

    #: The parsed vendored files by file name. Each entry holds the ``(path, mtime_ns, size)``
    #: stamp it was parsed at, so a file changed by a refresh is parsed again and its old entry is
    #: replaced: the cache holds at most one entry per vendored file name.
    _CACHED: ClassVar[Dict[str, Tuple[Tuple[str, int, int], Any]]] = {}

    @classmethod
    def _load(cls, filename: str) -> Any:
        """Parse one vendored file: JSON with ``json.load``, YAML with ``yaml.safe_load``."""
        with cls.path(filename).open(encoding="utf-8") as handle:
            if filename.endswith(".json"):
                return json.load(handle)
            return yaml.safe_load(handle)

    @classmethod
    def _load_cached(cls, filename: str) -> Any:
        """Return an independent copy of one vendored file, parsing it only when it changed.

        The vendored files are immutable contract copies, but a refresh during a long session may
        replace one; the cache keeps one entry per file name keyed by the path, modification time
        and size, as :meth:`pinned` is. Callers get a deep copy, so mutating what they receive
        cannot change the next caller's value or the cached parse.
        """
        path = cls.path(filename)
        status = path.stat()
        stamp = (str(path), status.st_mtime_ns, status.st_size)
        cached = cls._CACHED.get(filename)
        if cached is None or cached[0] != stamp:
            cached = (stamp, cls._load(filename))
            cls._CACHED[filename] = cached
        return copy.deepcopy(cached[1])

    @classmethod
    def measures(cls) -> Dict[str, Any]:
        """Return the parsed ``measures.yaml``; its ``measures`` key holds the catalogue list."""
        return cast(Dict[str, Any], cls._load_cached(cls.MEASURES_FILENAME))

    @classmethod
    def materials(cls) -> Dict[str, Any]:
        """Return the parsed ``materials.yaml``; its ``materials`` key holds the material rows.

        A request names a material by its row's ``asp_id``, and the translator reads the row's
        conductivity from here (calculation-request.md §1 rule 5). A spread is a ``{min, max}`` mapping, and an
        open end is ``max: .inf``, which ``yaml.safe_load`` reads as ``float("inf")``.
        """
        return cast(Dict[str, Any], cls._load_cached(cls.MATERIALS_FILENAME))

    #: The parsed ``PINNED.yaml`` by the file's path, modification time and size, at most one entry
    #: (:meth:`pinned`).
    _PINNED: ClassVar[Dict[Tuple[str, int, int], Dict[str, Any]]] = {}

    @classmethod
    def pinned(cls) -> Dict[str, Any]:
        """Return the parsed ``PINNED.yaml``: ``refreshed_at`` and the ``files`` mapping.

        ``files`` maps each vendored file name to its entry: ``repository``, ``ref``, ``path``,
        ``commit``, ``commit_date`` and ``sha256``, plus a ``note`` where
        :mod:`hisim.renovisor.contract.refresh` sets one. There is no top-level repository;
        each file records its own, since the copies come from two.

        The file is parsed once per process, and again only when its path, modification time or
        size changes: every request validation reads the contract triple from it twice, and parsing
        it each time took four fifths of a validation's time (about 2 ms per read). Each call returns
        a deep copy, so a caller that changes what it gets cannot change what the next caller gets.
        """
        path = cls.path(cls.PINNED_FILENAME)
        status = path.stat()
        stamp = (str(path), status.st_mtime_ns, status.st_size)
        if stamp not in cls._PINNED:
            cls._PINNED.clear()
            cls._PINNED[stamp] = cast(Dict[str, Any], cls._load(cls.PINNED_FILENAME))
        return copy.deepcopy(cls._PINNED[stamp])

    @classmethod
    def request_schema(cls) -> Dict[str, Any]:
        """Return the parsed ``calculation-request.schema.json``, the JSON Schema of the request.

        The translator validates every incoming request against this document itself rather than
        against a hand-written mirror of it, so the schema is the single source of truth for what
        a well-formed request is (step 8 section 3).

        Returns:
            The JSON Schema 2020-12 document as nested dictionaries and lists.
        """
        return cast(Dict[str, Any], cls._load_cached(cls.REQUEST_SCHEMA_FILENAME))

    @classmethod
    def request_mockup(cls) -> Dict[str, Any]:
        """Return the parsed ``calculation-request.mockup-1.yaml``: one worked calculation request.

        It is a 1975 Irish detached house with a five-measure package, in schema version 2. Every
        probe of the capability document is a one-change patch on it, and the end-to-end test runs
        it, so the one example that the frontend side and this translator both point at is the
        same bytes.

        Returns:
            The request as nested dictionaries and lists.
        """
        return cast(Dict[str, Any], cls._load_cached(cls.REQUEST_MOCKUP_FILENAME))

    @classmethod
    def resolved_inventory(cls) -> Dict[str, Any]:
        """Return the parsed ``homeinventory.resolved.yaml``: the document an inventory is validated against.

        An OpenAPI 3.1 document whose ``components.schemas.HomeInventoryInput`` is the schema of the
        request's ``home_inventory``, with ``already_performed_measures`` expanded to one key per
        measure that has a ``stage_zero`` (calculation-request.md §3.3).

        Returns:
            The document as nested dictionaries and lists.
        """
        return cast(Dict[str, Any], cls._load_cached(cls.RESOLVED_INVENTORY_FILENAME))

    #: The ``contract`` block's fields (calculation-request.md §3.2), each with the vendored file whose
    #: hash it states.
    CONTRACT_VERSION_FILES: ClassVar[Dict[str, str]] = {
        "home_inventory_version": HOME_INVENTORY_FILENAME,
        "measures_version": MEASURES_FILENAME,
        "materials_version": MATERIALS_FILENAME,
    }

    #: The prefix of a contract file version: the algorithm of the hash that follows it.
    VERSION_PREFIX: ClassVar[str] = "sha256:"

    @classmethod
    def contract_versions(cls) -> Dict[str, str]:
        """Return the contract triple this release implements, from the pinned hashes.

        Example: ``{"home_inventory_version": "sha256:9612...", "measures_version": "sha256:eb0e...",
        "materials_version": "sha256:91a5..."}``. A request stating any other triple is refused
        (``contract.version.unsupported``), and every mapping report states this one in its
        ``translator.contract`` block. The capability document does not carry it yet: neither the
        0.5.0 nor the 0.6.0 capability schema has a key for it (bead
        hisim-capability-term-paths-5d1a carries the schema change).

        Returns:
            The three fields of the request's ``contract`` block, in the block's order.
        """
        files = cls.pinned()["files"]
        return {field: f"{cls.VERSION_PREFIX}{files[name]['sha256']}" for field, name in cls.CONTRACT_VERSION_FILES.items()}

    @classmethod
    def contract_commit(cls) -> str:
        """Return the contract repository's commit the three contract files were copied at, for identification."""
        return str(cls.pinned()["files"][cls.MEASURES_FILENAME]["commit"])

    @classmethod
    def capabilities_schema(cls) -> Dict[str, Any]:
        """Return the parsed ``measure-capabilities.openapi.yaml``: the capability document's shape.

        Its ``components.schemas.ImplementedMeasures`` is the schema the document written by
        ``python -m hisim.renovisor capabilities`` is validated against.

        Returns:
            The OpenAPI 3.1 document as nested dictionaries and lists.
        """
        return cast(Dict[str, Any], cls._load_cached(cls.CAPABILITIES_SCHEMA_FILENAME))
