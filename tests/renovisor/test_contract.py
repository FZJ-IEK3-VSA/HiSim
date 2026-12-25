"""The vendored RenoVisor contract files match what ``PINNED.yaml`` says was copied.

A vendored copy is only trustworthy while it is byte-identical to the revision it claims to
come from. These tests recompute the SHA-256 of every vendored file and compare it with the
pin, so a hand edit or a half-done refresh fails the build. They also parse each file, so a copy
that is not valid YAML or JSON -- or a request schema that lost the definitions the validator
resolves -- is caught before any translation code reads it.

Four of the pinned files come from the contract repository -- the measure catalogue, the material
database, the home inventory schema and the resolver script that expands it -- and three from the
specs repository (``renovisorissues``, where the shared specifications live since 2026-09-23), each
at a named commit. One more is generated: the resolved inventory document, which the vendored
resolver writes from the vendored pair and whose currency the resolver's own ``--check`` proves.
The contract repository's ``openapi.yaml`` is not vendored (hisim-4p3n).
"""

import hashlib
import subprocess
import sys

from pathlib import Path
from typing import ClassVar, Tuple

import pytest

from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.contract.refresh import ContractRefresher, ContractSources
from hisim.renovisor.request import ValueType


@pytest.mark.base
class TestThePinRecordIsReadOnce:
    """``ContractFiles.pinned`` parses ``PINNED.yaml`` once per process and hands out copies."""

    def test_a_second_read_parses_nothing_and_a_change_to_the_copy_stays_with_its_caller(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Every validation reads the pin twice; the cache serves it, and no caller can change it for the next."""
        first = ContractFiles.pinned()
        loads = []
        monkeypatch.setattr(ContractFiles, "_load", classmethod(lambda cls, filename: loads.append(filename)))
        first["files"].clear()

        second = ContractFiles.pinned()
        assert not loads
        assert second["files"] and second == ContractFiles.pinned()

    def test_a_changed_file_is_read_again(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A refresh during a long session is not hidden: a pin record whose size changed is parsed anew."""
        monkeypatch.setattr(ContractFiles, "DIRECTORY", tmp_path)
        record = tmp_path / ContractFiles.PINNED_FILENAME
        record.write_text("refreshed_at: one\nfiles: {}\n", encoding="utf-8")
        assert ContractFiles.pinned()["refreshed_at"] == "one"

        record.write_text("refreshed_at: three\nfiles: {}\n", encoding="utf-8")
        assert ContractFiles.pinned()["refreshed_at"] == "three"


@pytest.mark.base
class TestVendoredContract:
    """Checks on the copies under ``hisim/renovisor/contract/``."""

    def test_every_pinned_file_exists_and_matches_its_hash(self) -> None:
        """Each file named in PINNED.yaml is present and hashes to the recorded SHA-256."""
        pin = ContractFiles.pinned()
        assert pin["files"], "PINNED.yaml names no files"
        for filename, entry in pin["files"].items():
            path = ContractFiles.path(filename)
            assert path.is_file(), f"{filename} is pinned but missing"
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            origin = f"{entry.get('repository', '?')}@{entry.get('commit', '?')}"
            assert actual == entry["sha256"], (
                f"{filename} differs from the pinned revision {origin}; run "
                "`python -m hisim.renovisor.contract.refresh <contract checkout> --specs <renovisorissues clone>` "
                "instead of editing the copy"
            )

    def test_every_file_records_its_repository_and_a_full_commit(self) -> None:
        """Both repositories are read at a git revision, so every copied file's pin names an immutable one."""
        repositories = {ContractSources.CONTRACT_REPOSITORY, ContractSources.SPECS_REPOSITORY}
        for filename, entry in ContractFiles.pinned()["files"].items():
            if filename in ContractSources.GENERATED:
                continue
            assert entry["repository"] in repositories, f"{filename}: unknown repository {entry.get('repository')}"
            assert len(entry["commit"]) == 40, f"{filename}: no full commit hash"
            assert entry["commit_date"], f"{filename}: no commit date"
            assert entry["path"], f"{filename}: no path inside the repository"

    def test_each_file_comes_from_the_repository_its_source_table_names(self) -> None:
        """The pin and :class:`ContractSources` agree on where every file lives, in both directions.

        Every pin entry has a source in ``CONTRACT_BY_FILENAME`` or ``SPECS_BY_FILENAME`` with the
        same repository, ref and path, and every source has a pin entry.
        """
        pinned = {
            filename: entry for filename, entry in ContractFiles.pinned()["files"].items()
            if filename not in ContractSources.GENERATED
        }
        sources = {
            filename: (repository, ref, path)
            for table, repository in (
                (ContractSources.CONTRACT_BY_FILENAME, ContractSources.CONTRACT_REPOSITORY),
                (ContractSources.SPECS_BY_FILENAME, ContractSources.SPECS_REPOSITORY),
            )
            for filename, (ref, path) in table.items()
        }
        assert set(pinned) == set(sources), (
            f"pinned without a source: {sorted(set(pinned) - set(sources))}; "
            f"a source without a pin: {sorted(set(sources) - set(pinned))}"
        )
        for filename, source in sources.items():
            entry = pinned[filename]
            recorded = (entry.get("repository"), entry.get("ref"), entry.get("path"))
            assert recorded == source, f"{filename} is pinned to {recorded}, but its source is {source}"

    def test_every_vendored_file_is_pinned(self) -> None:
        """No contract file lies beside PINNED.yaml without being recorded in it."""
        pinned = set(ContractFiles.pinned()["files"])
        present = {
            path.name
            for pattern in ("*.yaml", "*.json", "*.vendored")
            for path in ContractFiles.DIRECTORY.glob(pattern)
        } - {ContractFiles.PINNED_FILENAME}
        assert present == pinned, f"unpinned or missing contract files: {present ^ pinned}"

    def test_the_catalogue_is_the_revision_the_frozen_table_was_written_against(self) -> None:
        """50 measures, lowercase ids, ``options`` always a list (contract 12da9bb, route E)."""
        measures = ContractFiles.measures()["measures"]
        assert len(measures) == 50
        for measure in measures:
            assert measure["id"] == measure["id"].lower()
            assert isinstance(measure["options"], list)

    def test_every_value_type_the_catalogue_declares_is_one_the_table_knows(self) -> None:
        """Route E opens the file with ``value_types``; a type HiSim does not handle fails here, by name."""
        declared = set(ContractFiles.measures()["value_types"])
        assert declared <= {member.value for member in ValueType} - {ValueType.MATERIAL.value}

    def test_the_generated_inventory_document_is_pinned_with_its_generator_and_inputs(self) -> None:
        """The resolved document names the vendored resolver and the two vendored files it was written from."""
        entry = ContractFiles.pinned()["files"][ContractFiles.RESOLVED_INVENTORY_FILENAME]
        assert entry[ContractRefresher.GENERATOR_KEY] == ContractFiles.RESOLVER_FILENAME
        assert entry[ContractRefresher.INPUTS_KEY] == [ContractFiles.HOME_INVENTORY_FILENAME, ContractFiles.MEASURES_FILENAME]

    def test_the_resolved_inventory_document_is_what_the_vendored_pair_resolves_to(self) -> None:
        """The contract's own resolver, run with ``--check``, finds the shipped document current (T-CONTRACT)."""
        directory = ContractFiles.DIRECTORY
        completed = subprocess.run(
            [
                sys.executable,
                str(directory / ContractFiles.RESOLVER_FILENAME),
                "--inventory", str(directory / ContractFiles.HOME_INVENTORY_FILENAME),
                "--measures", str(directory / ContractFiles.MEASURES_FILENAME),
                "--check", str(directory / ContractFiles.RESOLVED_INVENTORY_FILENAME),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=ContractRefresher.RESOLVER_TIMEOUT_SECONDS,
        )
        assert completed.returncode == 0, completed.stderr

    def test_the_contract_triple_is_the_pinned_hashes_and_the_mockups(self) -> None:
        """The triple a request must state is ``sha256:`` and the pin of each file, and the vendored mockup states it."""
        versions = ContractFiles.contract_versions()
        files = ContractFiles.pinned()["files"]
        for field_name, filename in ContractFiles.CONTRACT_VERSION_FILES.items():
            assert versions[field_name] == f"sha256:{files[filename]['sha256']}"
        assert ContractFiles.request_mockup()["contract"] == versions

    def test_the_capability_schema_is_version_0_7_0_and_no_copy_is_held(self) -> None:
        """``measure-capabilities.openapi.yaml`` follows the specs repository, at 0.7.0 (contract a2dc2f4's access levels), the version the document implements."""
        files = ContractFiles.pinned()["files"]
        assert not any(entry.get(ContractRefresher.HELD_KEY) for entry in files.values())
        assert ContractFiles.capabilities_schema()["info"]["version"] == "0.7.0"

    def test_the_request_schema_and_the_mockup_are_readable_and_agree(self) -> None:
        """The vendored mockup validates against the vendored schema, which is the whole point."""
        from jsonschema import Draft202012Validator

        schema = ContractFiles.request_schema()
        assert schema["$schema"].endswith("2020-12/schema")
        assert schema["properties"]["schema_version"] == {"const": 2}
        Draft202012Validator(schema).validate(ContractFiles.request_mockup())

    def test_the_capability_schema_carries_the_shape_the_document_is_checked_against(self) -> None:
        """``ImplementedMeasures`` is what ``capabilities`` validates its output against."""
        schemas = ContractFiles.capabilities_schema()["components"]["schemas"]
        for name in (
            "ImplementedMeasures", "ImplementedMeasure", "ImplementedOption", "ImplementedField",
            "ImplementedValue", "ResultFields", "ResultField",
        ):
            assert name in schemas, f"measure-capabilities.openapi.yaml lacks {name}"

    def test_the_catalogue_parses_to_its_list(self) -> None:
        """``measures.yaml`` parses and exposes the top-level list the frozen table mirrors."""
        assert ContractFiles.measures()["measures"], "measures.yaml has no measures"


@pytest.mark.base
class TestTheMaterialDatabase:
    """``materials.yaml`` is vendored beside the catalogue it generates the ``material`` options of.

    The translator reads no material data (rule 5); the capability probe set does, to send real rows
    rather than invented materials (owner decision 2026-09-26, hisim-8mjc). The hash is checked with
    every other pinned file above; here, that the copy is the catalogue's own revision and has the
    shape the probe set reads.
    """

    def test_it_is_pinned_at_the_catalogue_revision(self) -> None:
        """Both contract files come from one commit, so the reverse lookup and the catalogue agree."""
        files = ContractFiles.pinned()["files"]
        materials, measures = files[ContractFiles.MATERIALS_FILENAME], files[ContractFiles.MEASURES_FILENAME]
        assert materials["repository"] == ContractSources.CONTRACT_REPOSITORY
        assert materials["commit"] == measures["commit"]

    def test_every_row_has_an_id_and_the_measures_it_may_go_into(self) -> None:
        """Each row names its ``asp_id`` once and lists only catalogue measures with a ``material`` option."""
        rows = ContractFiles.materials()["materials"]
        assert rows, "materials.yaml has no material rows"
        with_material = {
            measure["id"]
            for measure in ContractFiles.measures()["measures"]
            if any(option.get("name") == "material" for option in measure["options"])
        }
        ids = [row["asp_id"] for row in rows]
        assert len(ids) == len(set(ids)), "an asp_id appears twice"
        for row in rows:
            unknown = set(row.get("measures") or []) - with_material
            assert not unknown, f"{row['asp_id']} names measures without a material option: {sorted(unknown)}"


@pytest.mark.base
class TestTheSupersededDraftIsNotVendored:
    """``openapi.yaml`` is not vendored, and the pin records it nowhere.

    It is the contract repository's API description, which does not bind the request (its own
    ``Measure`` schema says so; calculation-request.md, normative files). It was kept here for the
    record only until the owner's decision of 2026-09-25 (hisim-4p3n) dropped the copy; this test is
    what would notice a refresh bringing it back. ``homeinventory.yaml``, dropped with it, came back
    on 2026-12-04 as the schema of the request's ``home_inventory``.
    """

    #: The file names this package deliberately does not hold, spelled out because there is no
    #: ``ContractFiles`` attribute for them.
    SUPERSEDED_FILENAMES: ClassVar[Tuple[str, ...]] = ("openapi.yaml",)

    def test_the_vendored_directory_holds_neither_file(self) -> None:
        """No copy of the API description beside the other vendored files."""
        for filename in self.SUPERSEDED_FILENAMES:
            assert not (ContractFiles.DIRECTORY / filename).exists(), f"{filename} is vendored again"

    def test_neither_the_pin_nor_the_sources_name_them(self) -> None:
        """``PINNED.yaml`` has no entry and :class:`ContractSources` no source for it."""
        pinned = ContractFiles.pinned()["files"]
        for filename in self.SUPERSEDED_FILENAMES:
            assert filename not in pinned
            assert filename not in ContractSources.CONTRACT_BY_FILENAME


@pytest.mark.base
class TestTheSpecsCheckout:
    """The spec copies equal the specs repository's ``origin/main`` wherever its clone exists.

    ``specs/`` of the specs repository is the single home of every specification the packages
    share; the copies under ``hisim/renovisor/contract/`` exist only because CI and the container
    image have no clone. On the machine that has one (:attr:`ContractSources.SPECS_CHECKOUT`), a
    copy that differs from the fetched ``origin/main`` is drift, and this test says so by name --
    a failure by design, since the copies are to follow the specs repository (owner decision
    2026-09-24); elsewhere it skips. It reads what the clone last fetched and fetches nothing itself.
    """

    @staticmethod
    def _git(checkout: Path, *arguments: str) -> "subprocess.CompletedProcess[bytes]":
        """Run one git command in the clone, failing the test by name when it hangs."""
        try:
            completed = subprocess.run(
                ["git", "-c", "safe.directory=*", *arguments],
                cwd=checkout,
                capture_output=True,
                check=False,
                timeout=ContractRefresher.GIT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            pytest.fail(
                f"`git {' '.join(arguments)}` in {checkout} did not finish within "
                f"{ContractRefresher.GIT_TIMEOUT_SECONDS} s"
            )
        return completed

    def test_every_spec_copy_equals_the_specs_repository(self) -> None:
        """Byte-for-byte equality with ``origin/main:specs/…``, or a skip where there is no clone."""
        assert ContractSources.SPECS_BY_FILENAME, (
            "nothing is vendored from the specs repository any more; drop this test rather than let it pass vacuously"
        )
        checkout = Path(ContractSources.SPECS_CHECKOUT)
        # ``git rev-parse --git-dir`` rather than a look for a ``.git`` directory: in a worktree it is a file.
        if not checkout.is_dir() or self._git(checkout, "rev-parse", "--git-dir").returncode != 0:
            pytest.skip(f"{checkout} is not a git clone on this machine; CI and the image vendor the files instead")
        pinned = ContractFiles.pinned()["files"]
        stale = sorted(
            {entry["commit"] for name, entry in pinned.items() if name in ContractSources.SPECS_BY_FILENAME}
            - {commit for commit in (entry["commit"] for entry in pinned.values() if "commit" in entry)
               if self._git(checkout, "cat-file", "-e", f"{commit}^{{commit}}").returncode == 0}
        )
        if stale:
            pytest.skip(f"{checkout} has not fetched {', '.join(stale)}, which the copies are pinned at; it is behind them")
        for filename, (default_ref, path) in ContractSources.SPECS_BY_FILENAME.items():
            # A copy held at its pin (refresh --keep) is compared with the commit it is held at.
            ref = pinned[filename]["commit"] if pinned[filename].get(ContractRefresher.HELD_KEY) else default_ref
            shown = self._git(checkout, "show", f"{ref}:{path}")
            assert shown.returncode == 0, f"{filename} is vendored from {ref}:{path}, which the clone does not have"
            assert ContractFiles.path(filename).read_bytes() == shown.stdout, (
                f"{filename} differs from {ref}:{path} in {checkout}; run "
                "`python -m hisim.renovisor.contract.refresh <contract checkout> --specs <renovisorissues clone>` "
                "rather than editing the copy"
            )
