"""The vendored copies of the RenoVisor contract that this HiSim speaks.

The contract lives in two repositories. From ``climatemedia/renovisor-api-contract``, which is
co-owned by the RenoVisor teams and holds only contract files at its root, come ``measures.yaml``
(the catalogue of renovation measures), ``materials.yaml`` (the material database the catalogue's
``material`` options are generated from), ``homeinventory.yaml`` (what a home inventory may state)
and ``.github/scripts/resolve_inventory_measures.py``, the resolver that expands the inventory's one
reference to the catalogue into a self-contained document. The resolver is vendored byte for byte
under the name ``resolve_inventory_measures.py.vendored``: it is the contract's code, not HiSim's,
so no linter of this repository should read it, and it runs as a script
(``python resolve_inventory_measures.py.vendored ...``) whatever its name.
``calculation-request.schema.json`` (the request the translator validates against),
``calculation-request.mockup-1.yaml`` (the worked example every probe set anchors on) and
``measure-capabilities.openapi.yaml`` (the shape of the capability document the translator
generates) come from ``specs/`` of the ``renovisorissues`` project on jugit, where the shared
specifications live since 2026-09-23 beside the packages' issues. This package holds a copy of each,
together with ``PINNED.yaml``, which records the repository, the commit and the content hash every
copy had when it was taken.

One file is generated rather than copied: ``homeinventory.resolved.yaml``, which the vendored
resolver writes from the vendored ``homeinventory.yaml`` and ``measures.yaml`` when the copies are
refreshed, and which ``tests/renovisor/test_contract.py`` checks with the resolver's ``--check``, so
it cannot go stale. ``homeinventory.yaml`` and the resolved document are vendored for the calculation
request's coming schema version 2, whose ``home_inventory`` is the contract's inventory and is
validated against the resolved document (calculation-request.md §6 step 2); the request of schema
version 1 this translator reads does not use them yet.

The translator still reads no material data at run time: rule 5 of the contract has the request
carry a material's physical properties and its ``asp_id`` as provenance only, so
``materials.yaml`` is read by the capability probe set alone, which sends real rows of it
(:class:`hisim.renovisor.capabilities.MaterialRows`) rather than inventing materials. It was dropped
on 2026-09-20 as a file nothing read and vendored again on 2026-09-26 for exactly that use (owner
decision, hisim-8mjc). The check that every ``material`` option value of ``measures.yaml`` resolves
to exactly one material row stays with both files in the contract repository.

Why copies and not a dependency: the decision of 2026-09-15 (``roadmap/renovisor/challenges.md``,
Q28) was "vendored copy for now"; where the master version of the contract lives is still to be
discussed in the project, and the installable-package option is on the table. Until then the
copies are made safe by :mod:`hisim.renovisor.contract.refresh`, which is the only sanctioned way
to change these files, and by ``tests/renovisor/test_contract.py``, which fails when a copy no
longer matches the hash ``PINNED.yaml`` records -- so a hand edit of a vendored copy, or a refresh
that forgot to update the pin, is a failing build rather than silent drift.

The contract repository's ``openapi.yaml`` is not vendored (owner decision 2026-09-25,
hisim-4p3n): it is the v0.3 draft written before the energy-system redesign, superseded by
``calculation-request.schema.json``, and was kept here for the record only; the one thing HiSim read
from it, the example values of the three mocked KPIs, are HiSim's own constants now
(:class:`hisim.renovisor.kpis.MockedKpis`). ``homeinventory.yaml``, dropped with it, came back on
2026-12-04 as the schema of the coming request's ``home_inventory``.

Reading the copies::

    from hisim.renovisor.contract import ContractFiles
    catalogue = ContractFiles.measures()          # parsed measures.yaml
    materials = ContractFiles.materials()         # parsed materials.yaml
    schema = ContractFiles.request_schema()       # parsed calculation-request.schema.json
    mockup = ContractFiles.request_mockup()       # parsed calculation-request.mockup-1.yaml, route E ids
    shape = ContractFiles.capabilities_schema()   # parsed measure-capabilities.openapi.yaml
    pin = ContractFiles.pinned()                  # parsed PINNED.yaml

Refreshing them from local clones of the two repositories. ``--specs`` is required and has no
default: it names the ``renovisorissues`` clone to refresh the three spec copies from (on the
machine the agents share, ``/home/renovisorissues/repo``), or is ``''`` to keep them and their
pins while only the contract repository is refreshed; ``--keep FILE`` holds one file at its pin::

    python -m hisim.renovisor.contract.refresh ~/renovisor-api-contract --specs /home/renovisorissues/repo
    python -m hisim.renovisor.contract.refresh ~/renovisor-api-contract --specs ''
"""

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, cast

import yaml


class ContractFiles:
    """Locates and parses the vendored contract files.

    Every accessor reads the file beside this module and returns the parsed YAML as plain
    dictionaries and lists, exactly as ``yaml.safe_load`` produces them. Nothing is cached,
    because the files are small and a cache would hide a refresh that happened during a long
    test session.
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

    @classmethod
    def _load(cls, filename: str) -> Any:
        """Parse one vendored YAML file with ``yaml.safe_load``."""
        with cls.path(filename).open(encoding="utf-8") as handle:
            return yaml.safe_load(handle)

    @classmethod
    def measures(cls) -> Dict[str, Any]:
        """Return the parsed ``measures.yaml``; its ``measures`` key holds the catalogue list."""
        return cast(Dict[str, Any], cls._load(cls.MEASURES_FILENAME))

    @classmethod
    def materials(cls) -> Dict[str, Any]:
        """Return the parsed ``materials.yaml``; its ``materials`` key holds the material rows.

        Only the capability probe set reads it (:class:`hisim.renovisor.capabilities.MaterialRows`);
        the translator reads no catalogue (rule 5). A spread is a ``{min, max}`` mapping, and an
        open end is ``max: .inf``, which ``yaml.safe_load`` reads as ``float("inf")``.
        """
        return cast(Dict[str, Any], cls._load(cls.MATERIALS_FILENAME))

    @classmethod
    def pinned(cls) -> Dict[str, Any]:
        """Return the parsed ``PINNED.yaml``: ``refreshed_at`` and the ``files`` mapping.

        ``files`` maps each vendored file name to its entry: ``repository``, ``ref``, ``path``,
        ``commit``, ``commit_date`` and ``sha256``, plus a ``note`` where
        :mod:`hisim.renovisor.contract.refresh` sets one. There is no top-level repository;
        each file records its own, since the copies come from two.
        """
        return cast(Dict[str, Any], cls._load(cls.PINNED_FILENAME))

    @classmethod
    def request_schema(cls) -> Dict[str, Any]:
        """Return the parsed ``calculation-request.schema.json``, the JSON Schema of the request.

        The translator validates every incoming request against this document itself rather than
        against a hand-written mirror of it, so the schema is the single source of truth for what
        a well-formed request is (step 8 section 3).

        Returns:
            The JSON Schema 2020-12 document as nested dictionaries and lists.
        """
        with cls.path(cls.REQUEST_SCHEMA_FILENAME).open(encoding="utf-8") as handle:
            return cast(Dict[str, Any], json.load(handle))

    #: The measure ids the vendored mockup spells as they were before contract ``12da9bb`` (route E,
    #: 2026-12-04), each with the id the catalogue gives it now. The mockup comes from the specs
    #: repository at a pin this package does not move (renovisorissues 15bf576), and its package
    #: still names ``heating_installation``; :meth:`request_mockup` renames it, so every probe and
    #: test runs a request the catalogue accepts. ``tests/renovisor/test_contract.py`` fails once the
    #: vendored mockup no longer carries an id named here, which is when this table is deleted
    #: (bead hisim-route-e-request-wrapper-16cb).
    MOCKUP_MEASURE_RENAMES: ClassVar[Dict[str, str]] = {"heating_installation": "heat_distribution_system"}

    @classmethod
    def request_mockup(cls) -> Dict[str, Any]:
        """Return the parsed ``calculation-request.mockup-1.yaml``: one worked calculation request.

        It is a 1975 Irish detached house with a five-measure package. Every probe of the
        capability document is a one-change patch on it, and the end-to-end test runs it, so the
        one example that the frontend side and this translator both point at is the same bytes --
        but for the measure ids :attr:`MOCKUP_MEASURE_RENAMES` renames. Example: the mockup's
        ``{"id": "heating_installation", ...}`` comes back as ``{"id": "heat_distribution_system", ...}``.

        Returns:
            The request as nested dictionaries and lists.
        """
        mockup = cast(Dict[str, Any], cls._load(cls.REQUEST_MOCKUP_FILENAME))
        for measure in mockup.get("measures") or []:
            if isinstance(measure, dict) and measure.get("id") in cls.MOCKUP_MEASURE_RENAMES:
                measure["id"] = cls.MOCKUP_MEASURE_RENAMES[measure["id"]]
        return mockup

    @classmethod
    def capabilities_schema(cls) -> Dict[str, Any]:
        """Return the parsed ``measure-capabilities.openapi.yaml``: the capability document's shape.

        Its ``components.schemas.ImplementedMeasures`` is the schema the document written by
        ``python -m hisim.renovisor capabilities`` is validated against.

        Returns:
            The OpenAPI 3.1 document as nested dictionaries and lists.
        """
        return cast(Dict[str, Any], cls._load(cls.CAPABILITIES_SCHEMA_FILENAME))
