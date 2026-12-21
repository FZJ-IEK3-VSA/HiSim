"""Tests for public utility functions in :mod:`hisim.utils`.

These tests target regressions flagged during docstring review of
``hisim/utils.py``: the ``get_cache_entry`` cache-path generation and the
memoized smart-appliance loader.
"""

import os
import pathlib
import subprocess
import sys
import textwrap

import pytest

from hisim import utils
from hisim.caching import CacheEntryMetadata, CacheSettings
from hisim.simulationparameters import SimulationParameters


@pytest.mark.base
def test_get_cache_entry_returns_cache_path_for_valid_parameters(
    tmp_path: pathlib.Path,
) -> None:
    """``get_cache_entry`` returns a cache path for valid ``SimulationParameters``.

    Directories resolve via ``my_simulation_parameters.cache_locations()``
    (the explicit ``cache_directories`` outrank ``HISIM_CACHE_DIRECTORIES``), and
    the entry is returned for the hashed cache filename.
    """

    my_simulation_parameters = SimulationParameters.one_day_only(
        year=2021, seconds_per_timestep=3600
    )
    my_simulation_parameters.cache_directories = [str(tmp_path)]
    entry = utils.get_cache_entry(
        component_key="demo",
        key_material="the key material",
        my_simulation_parameters=my_simulation_parameters,
        cache_dir_path=None,
    )
    assert entry.exists is False
    assert entry.path.startswith(str(tmp_path))
    assert entry.path.endswith(".cache")


@pytest.mark.base
def test_hisimpath_cache_dir_is_the_checkout_hisim_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """``HISIMPATH``'s cache entries resolve to the checkout-root ``.hisim-cache``, not ``hisim/inputs/cache``.

    Catches: a stale hard-coded path under the shipped input tree.
    """
    monkeypatch.delenv(CacheSettings.Variables.DIRECTORIES, raising=False)
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    expected = str(repo_root / ".hisim-cache")

    assert utils.HISIMPATH["cache_dir"] == expected
    assert utils.HISIMPATH["cache_indices"] == os.path.join(expected, "cache_indices.json")
    assert not utils.HISIMPATH["cache_dir"].startswith(str(repo_root / "hisim" / "inputs"))


@pytest.mark.base
def test_hisimpath_cache_dir_resolves_lazily_and_refuses_outside_a_checkout(
    tmp_path: pathlib.Path,
) -> None:
    """An installed package can import ``hisim.utils`` in a fresh interpreter; only the default cache refuses.

    Catches: resolving the default eagerly at import time, which would break a configured installed HiSim,
    ignoring ``HISIM_CACHE_DIRECTORIES`` in ``HISIMPATH``, or a mapping whose iterated keys omit the lazy
    cache entries. The child process proves the import path rather than reusing the already-imported module.
    """
    repo_root = pathlib.Path(__file__).resolve().parent.parent
    package_directory = tmp_path / "site-packages" / "hisim"
    package_directory.mkdir(parents=True)
    cache_paths_file = package_directory / "cache_paths.py"
    cache_paths_file.write_text("", encoding="utf-8")
    configured = tmp_path / "configured-cache"
    program = textwrap.dedent(
        """
        import os
        import sys

        import hisim.cache_paths as cache_paths
        cache_paths.__file__ = sys.argv[1]
        import hisim.utils as utils
        from hisim.cache_paths import DefaultCacheDirectoryError

        configured = sys.argv[2]
        assert utils.HISIMPATH["cache_dir"] == configured
        assert utils.HISIMPATH["cache_indices"] == os.path.join(configured, "cache_indices.json")
        mapping = dict(utils.HISIMPATH)
        assert mapping["cache_dir"] == configured
        assert mapping["cache_indices"] == os.path.join(configured, "cache_indices.json")
        assert utils.HISIMPATH.copy()["cache_dir"] == configured
        assert "cache_dir" in utils.HISIMPATH and "cache_indices" in utils.HISIMPATH
        assert len(utils.HISIMPATH) == len(list(utils.HISIMPATH))
        assert utils.HISIMPATH.get("cache_dir") == configured
        assert utils.HISIMPATH.get("not_a_path", "fallback") == "fallback"

        del os.environ["HISIM_CACHE_DIRECTORIES"]
        for key in ("cache_dir", "cache_indices"):
            try:
                utils.HISIMPATH[key]
            except DefaultCacheDirectoryError as error:
                assert "HISIM_CACHE_DIRECTORIES" in str(error)
            else:
                raise AssertionError(f"{key} did not refuse outside a checkout")
        assert utils.HISIMPATH.get("cache_dir", "fallback") == "fallback"
        """
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(repo_root) + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    environment[CacheSettings.Variables.DIRECTORIES] = str(configured)
    completed = subprocess.run(  # nosec B603 - fixed argument vector, no shell
        [sys.executable, "-c", program, str(cache_paths_file), str(configured)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


@pytest.mark.base
def test_get_cache_entry_names_the_entry_after_its_key_material_alone(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a lookup that adds the run to the key material, or that lets the environment beat the argument.

    The entry is named after the hash of the key material it is given, so two runs of different windows find
    the same entry; the ``cache_dir_path`` argument outranks ``HISIM_CACHE_DIRECTORIES``; an entry written through the
    returned entry is found again and records that material.
    """
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path / "environment"))
    week = SimulationParameters.one_week_only(year=2021, seconds_per_timestep=60)
    day = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    directory = str(tmp_path / "argument")

    entry = utils.get_cache_entry("demo", "the key material", week, cache_dir_path=directory)

    assert not entry.exists
    assert entry.path == os.path.join(directory, f"demo_{CacheEntryMetadata.hash_of('the key material')}.cache")
    with entry.writing() as temporary_path:
        pathlib.Path(temporary_path).write_text("content", encoding="utf-8")
    found = utils.get_cache_entry("demo", "the key material", day, cache_dir_path=directory)
    assert found.exists and found.path == entry.path
    assert pathlib.Path(CacheEntryMetadata.metadata_filepath(entry.path)).read_text(encoding="utf-8") == "the key material"
    assert utils.get_cache_entry("demo", "the key material", day).path.startswith(str(tmp_path / "environment"))


@pytest.mark.base
def test_load_smart_appliance_memoizes_file_read() -> None:
    """``load_smart_appliance`` must parse the smart-devices JSON once per process.

    Repeated calls share a single parsed dict (via ``lru_cache`` on
    ``_load_smart_appliances_file``) so the file is opened and ``json.load``-ed
    at most once; only the dict lookup (plus a cheap deep copy of the entry)
    runs per call. The returned data and the ``KeyError`` on a missing name must
    be unchanged from the uncached behaviour.
    """
    import json

    from hisim.utils import HISIMPATH, _load_smart_appliances_file

    path = HISIMPATH["smart_appliances"]
    if not os.path.isfile(path):
        pytest.skip(f"smart-appliances database not found at {path}")
    with open(path, encoding="utf-8") as fh:
        fresh = json.load(fh)
    if "Battery" not in fresh:
        pytest.skip("smart-appliances database has no 'Battery' entry")

    _load_smart_appliances_file.cache_clear()
    try:
        first = utils.load_smart_appliance("Battery")
        second = utils.load_smart_appliance("Battery")

        # Each call returns an independent deep copy, so identity differs but
        # the contents are equal.
        assert first is not second
        assert first == second == fresh["Battery"]

        # The file is read exactly once; the second call is a cache hit.
        # astroid mis-models functools.lru_cache's cache_info() built-in as a
        # BoundMethod with an implicit self but zero formal parameters, so
        # pylint reports a spurious extra positional argument; the runtime
        # call is correct (cache_info() takes no arguments).
        info = _load_smart_appliances_file.cache_info()  # pylint: disable=too-many-function-args
        assert info.misses == 1
        assert info.hits >= 1

        # KeyError on a missing name is preserved (identical dict lookup).
        with pytest.raises(KeyError):
            utils.load_smart_appliance("Definitely Not An Appliance")
    finally:
        _load_smart_appliances_file.cache_clear()


@pytest.mark.base
def test_load_smart_appliance_returns_independent_copies(monkeypatch, tmp_path) -> None:
    """Mutating a returned appliance entry must not corrupt the shared cache.

    ``_load_smart_appliances_file`` is memoized, so without a defensive copy
    every caller would receive a reference into the same cached dict. A caller
    that mutates its entry would then silently corrupt the data seen by every
    subsequent component initialization in a parametric study.
    ``load_smart_appliance`` therefore returns a deep copy of the looked-up
    entry; this test pins that contract using a self-contained fixture so it
    does not depend on the real smart-devices database.
    """
    import json

    from hisim.utils import _load_smart_appliances_file

    database = {
        "TestAppliance": [
            {"Manufacturer": "ACME", "Model": "X", "Capacity": 5.0},
            {"Manufacturer": "ACME", "Model": "Y", "Capacity": 10.0},
        ]
    }
    path = tmp_path / "smart_devices.json"
    path.write_text(json.dumps(database), encoding="utf-8")

    monkeypatch.setitem(utils.HISIMPATH, "smart_appliances", str(path))
    _load_smart_appliances_file.cache_clear()
    try:
        first = utils.load_smart_appliance("TestAppliance")

        # Mutate the returned entry in place and append to it.
        first[0]["Capacity"] = 999.0
        first.append({"Manufacturer": "EVIL", "Model": "Z", "Capacity": 0.0})

        # A fresh call must see the uncorrupted cached data.
        second = utils.load_smart_appliance("TestAppliance")
        assert second == database["TestAppliance"]
        assert second[0]["Capacity"] == 5.0
        assert len(second) == 2
        assert first is not second
    finally:
        _load_smart_appliances_file.cache_clear()


@pytest.mark.base
def test_load_smart_appliances_file_rejects_non_dict_json(monkeypatch, tmp_path) -> None:
    """A smart-devices file whose top-level JSON is not an object fails loudly.

    Without a runtime check, a malformed file (e.g. a JSON list) would be
    cached and only surface as a confusing ``TypeError`` on the first
    ``__getitem__`` in ``load_smart_appliance``. The loader validates the
    structure immediately so the error is reported at the source.
    """
    from hisim.utils import _load_smart_appliances_file

    path = tmp_path / "bad_smart_devices.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")

    monkeypatch.setitem(utils.HISIMPATH, "smart_appliances", str(path))
    _load_smart_appliances_file.cache_clear()
    try:
        with pytest.raises(ValueError, match="JSON object keyed by appliance name"):
            utils.load_smart_appliance("Anything")
    finally:
        _load_smart_appliances_file.cache_clear()
