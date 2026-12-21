"""Tests for the manifest of a preparation (hisim/preparation/manifest.py): what it lists, where the files are, the file."""

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, List, Sequence

import pytest

from hisim.caching.client import CacheClient
from hisim.caching.locations import CacheLocations
from hisim.preparation.manifest import ManifestEntry, ManifestLine, PreparationManifest, PreparationManifestError
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.step import PreparationStep, PreparedKind
from hisim.preparation.store import PreparedSeriesStore
from tests.preparation.doubles import Configuration, NumberRequest, Producer, Steps, configuration

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@dataclass
class Parameters:
    """The one thing of the run's parameters the manifest reads: the cache directories."""

    cache_directory: str

    def cache_locations(self) -> CacheLocations:
        """Return the one cache directory."""
        return CacheLocations([self.cache_directory])


@dataclass
class FilingProducer(Producer):
    """Answers like :class:`Producer` and files each answer in the cache, as a producer of a filed kind does."""

    step: Any = None

    def __call__(self, requests: Sequence[NumberRequest], simulation_parameters: Any) -> List[Any]:
        """Answer the requests and write each answer into its cache entry."""
        answers = super().__call__(requests, simulation_parameters)
        for request, answer in zip(requests, answers):
            entry = CacheClient.from_environment().lookup_producer(self.step.cache_key_of(request), simulation_parameters.cache_locations())
            with entry.writing() as temporary_path:
                Path(temporary_path).write_text(str(answer), encoding="utf-8")
        return answers


class Prepared:
    """Runs the phase over doubles whose numbers step files its results and whose sums step holds them in memory."""

    @staticmethod
    def filing_step(files: bool = True) -> PreparationStep:
        """The numbers step with a producer that files its answers; ``files=False`` files nothing although declared."""
        producer = FilingProducer() if files else Producer()
        step = replace(Steps.numbers(producer), filed_request_types=(NumberRequest,))
        if isinstance(producer, FilingProducer):
            producer.step = step
        return step

    @classmethod
    def store_of(cls, configurations: Sequence[Any], parameters: Parameters) -> PreparedSeriesStore:
        """Run the phase over the configurations and return its store."""
        store = PreparedSeriesStore()
        PreparationPhase.run(configurations, parameters, store)
        return store


@pytest.mark.base
def test_the_manifest_lists_each_filed_result_in_request_order_and_leaves_out_what_is_held_in_memory(tmp_path: Path) -> None:
    """Catches a manifest that lists the run series, reorders a household's entries or names a file that is not there."""
    parameters = Parameters(str(tmp_path))
    step = Prepared.filing_step()
    with_steps = Configuration.with_steps(step, Steps.sums(Producer()))
    configurations = [configuration(with_steps, "Occupancy", 2, 1), configuration(Configuration, "Battery")]
    store = Prepared.store_of(configurations, parameters)

    manifest = PreparationManifest.of(configurations, store, parameters)

    [line] = manifest.lines
    assert (line.configuration, line.kind) == (configurations[0].component_id.key, PreparedKind.LPG_HOUSEHOLD_RESULT)
    assert [entry.key for entry in line.entries] == [step.key_of(NumberRequest(2)), step.key_of(NumberRequest(1))]
    assert [Path(entry.cache_file).read_text(encoding="utf-8") for entry in line.entries] == ["20", "10"]


@pytest.mark.base
def test_a_step_that_files_none_of_its_requests_gives_no_line(tmp_path: Path) -> None:
    """Catches a line for a configuration whose results are all held in memory, such as a shipped profile."""
    parameters = Parameters(str(tmp_path))
    step = replace(Steps.numbers(Producer()), filed_request_types=(str,))
    configurations = [configuration(Configuration.with_steps(step), "Occupancy", 1)]

    assert not PreparationManifest.of(configurations, Prepared.store_of(configurations, parameters), parameters).lines


@pytest.mark.base
def test_cache_file_of_finds_a_filed_result_and_refuses_one_the_producer_did_not_file(tmp_path: Path) -> None:
    """Catches a manifest naming a cache file that does not exist, which the Rust engine would fail to read later."""
    parameters = Parameters(str(tmp_path))
    step = Prepared.filing_step()
    Prepared.store_of([configuration(Configuration.with_steps(step), "Occupancy", 3)], parameters)

    assert Path(PreparationManifest.cache_file_of(step, NumberRequest(3), parameters)).read_text(encoding="utf-8") == "30"
    with pytest.raises(PreparationManifestError, match="is in no cache directory"):
        PreparationManifest.cache_file_of(step, NumberRequest(4), parameters)


@pytest.mark.base
def test_a_declared_filed_result_missing_from_the_cache_fails_the_manifest(tmp_path: Path) -> None:
    """Catches a manifest that silently drops a household whose entry is missing."""
    parameters = Parameters(str(tmp_path))
    configurations = [configuration(Configuration.with_steps(Prepared.filing_step(files=False)), "Occupancy", 1)]
    store = Prepared.store_of(configurations, parameters)

    with pytest.raises(PreparationManifestError):
        PreparationManifest.of(configurations, store, parameters)


@pytest.mark.base
def test_write_puts_one_json_object_per_line_into_the_directory(tmp_path: Path) -> None:
    """Catches the file named otherwise, or its objects missing the key, the kind or the cache file."""
    manifest = PreparationManifest(
        lines=(ManifestLine(configuration="Occupancy", kind=PreparedKind.LPG_HOUSEHOLD_RESULT, entries=(ManifestEntry(key="k", cache_file="/c/f.cache"),)),)
    )

    path = manifest.write(str(tmp_path))

    assert Path(path) == tmp_path / PreparationManifest.FILE_NAME
    assert json.loads(Path(path).read_text(encoding="utf-8")) == [
        {"configuration": "Occupancy", "kind": "lpg_household_result", "entries": [{"key": "k", "cache_file": "/c/f.cache"}]}
    ]
    assert json.loads(Path(path).read_text(encoding="utf-8")) == manifest.as_json()
