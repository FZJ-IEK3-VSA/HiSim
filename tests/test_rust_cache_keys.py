"""The cache keys ``hisim_rust_cache`` computes agree with Python's, character for character (D19, bead 4fhq.60).

A run without Python finds a prepared series by its cache key. The build embeds the producers' fingerprints
(:mod:`hisim.rust_engine.producer_manifest`); the run computes the DTO's canonical JSON, the key material and its
digest, and the LoadProfileGenerator connector's legacy key. Every case runs as each implementation:

- ``standin``: :mod:`tests.rust_references.cache_keys`, the keys stated in Python with the components' own code;
- ``rust``: the module ``hisim_rust_cache`` (``rust/python/hisim-rust-cache``), whose functions of the same names and
  arguments are the plain crate ``rust/hisim-cache``'s, built with ``HISIM_PRODUCER_MANIFEST`` naming this
  environment's manifest. Skipped when it is not installed, unless ``HISIM_CACHE_KEYS_REQUIRED`` is set.

``HISIM_CACHE_KEYS_IMPLEMENTATIONS`` (comma separated) limits the implementations, as a gate does. Two oracles:

- the components themselves: every golden setup at 900 s and 60 s is built and prepared, and every key its producers
  are looked up under (:meth:`CacheKey.for_producer`) and every occupancy's minute-profile key, with the digest in its
  entry's file name, is computed again from text: the DTO JSON re-indented with its keys reversed, the occupancy's key
  view re-indented;
- generated values (:func:`generated_value`) holding what a key rarely does: floats from random bits, subnormal and
  huge, negative zero, large ints, strings with quotes, backslashes, control and non-ASCII characters (astral planes
  included), nested empty containers; compared with Python's ``json.dumps`` in the two forms.
"""

import importlib
import importlib.util
import json
import math
import os
import random
import re
import struct
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from hisim.calculation_scope import CalculationScope
from hisim.components.building.building import Building
from hisim.caching.keys import CacheKey
from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnector
from hisim.energy_system.executor import build_energy_system
from hisim.rust_engine import producer_manifest as manifest_module
from hisim.simulationparameters import SimulationParameters
from tests.rust_references import cache_keys
from tests.test_rust_wiring import GOLDEN_SETUPS, STEP_LENGTHS_IN_SECONDS

#: The implementations every case runs as.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_CACHE_KEYS_IMPLEMENTATIONS", "standin,rust").split(",") if name)

#: Set, the Rust module must be installed: a missing module fails instead of skipping.
REQUIRED_VARIABLE = "HISIM_CACHE_KEYS_REQUIRED"

#: The Python module of the Rust implementation.
RUST_MODULE = "hisim_rust_cache"

#: The repository's root, where the producers' sources are scanned for their artifact kinds.
REPOSITORY = Path(__file__).resolve().parents[1]


def implementation_module(name: str) -> Any:
    """The module whose functions the implementation is."""
    if name == "standin":
        return cache_keys
    if os.environ.get(REQUIRED_VARIABLE):
        return importlib.import_module(RUST_MODULE)
    return pytest.importorskip(RUST_MODULE)


def installed_implementations() -> List[str]:
    """The implementations a case that checks all of them runs: a Rust module not installed is left out, unless
    ``HISIM_CACHE_KEYS_REQUIRED`` asks for it, in which case its import fails the case."""
    return [name for name in IMPLEMENTATIONS if name != "rust" or os.environ.get(REQUIRED_VARIABLE) or importlib.util.find_spec(RUST_MODULE)]


@pytest.fixture(name="implementation", params=IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> Any:
    """The module of the implementation under test."""
    return implementation_module(str(request.param))


def reversed_keys(value: Any) -> Any:
    """The value with the keys of every mapping in reverse order, so a canonical form must sort them itself."""
    if isinstance(value, dict):
        return {key: reversed_keys(value[key]) for key in reversed(list(value))}
    if isinstance(value, list):
        return [reversed_keys(item) for item in value]
    return value


# --- the components' own keys -----------------------------------------------------------------------------------------


def prepared_keys(setup: str, seconds_per_timestep: int, directory: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """Build and prepare a golden setup; return every producer key its components computed and its occupancies' keys.

    Returns:
        ``producers``: the :class:`CacheKey` of every lookup, the buildings' solar gains asked for as their first step
        asks; ``occupancy``: per request, its key view's JSON, the year,
        the key material and the digest in its entry's file name.
    """
    produced: List[CacheKey] = []
    original = CacheKey.for_producer

    def recording(cls: Any, artifact_kind: str, producer_module: Any, dto: Any) -> CacheKey:
        del cls  # the original is bound to CacheKey already
        key = original(artifact_kind, producer_module, dto)
        produced.append(key)
        return key

    monkeypatch.setattr(CacheKey, "for_producer", classmethod(recording))
    results = directory / "results"
    occupancy: List[Tuple[str, int, str, str]] = []
    with CalculationScope.open(label=setup, run_directory=str(results)):
        parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)
        parameters.result_directory = str(results)
        simulator = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None).simulator
        simulator.prepare_calculation()
        for wrapper in simulator.wrapped_components:
            component = wrapper.my_component
            if isinstance(component, Building):
                # The building looks its solar gains up at its first step, not in its preparation.
                component.cache_entry(component.build_solar_gains_inputs())
            if isinstance(component, UtspLpgConnector):
                entries, configs = component.minute_profile_cache_entries_of_households(None)
                for entry, config in zip(entries, configs):
                    digest = re.fullmatch(r".*_([0-9a-f]{64})\.cache", Path(entry.path).name)
                    assert digest, entry.path
                    material = UtspLpgConnector.minute_profile_key_material(config, parameters)
                    occupancy.append((config.cache_key_view().to_json(), parameters.year, material, digest.group(1)))
    return {"producers": produced, "occupancy": occupancy}


@pytest.mark.system_setups
@pytest.mark.parametrize("step", STEP_LENGTHS_IN_SECONDS)
@pytest.mark.parametrize("setup", GOLDEN_SETUPS)
def test_the_keys_of_a_golden_setup_are_its_components_keys(setup: str, step: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every implementation computes, from text, exactly the key material and digest a prepared golden setup looked up."""
    found = prepared_keys(setup, step, tmp_path, monkeypatch)
    for name in installed_implementations():
        module = implementation_module(name)
        for key in found["producers"]:
            text = json.dumps(reversed_keys(json.loads(key.dto_json)), indent=2)
            assert module.canonical_json(text) == key.dto_json, f"{name}: {key.artifact_kind} DTO"
            assert module.producer_key(key.artifact_kind, text) == (key.material, key.digest), f"{name}: {key.artifact_kind} key"
        for view, year, material, digest in found["occupancy"]:
            text = json.dumps(json.loads(view), indent=2)
            assert module.legacy_json(text) == view, f"{name}: occupancy key view"
            assert module.lpg_minute_profile_key(text, year) == (material, digest), f"{name}: occupancy key"


@pytest.mark.system_setups
def test_the_golden_setups_compute_every_kind_of_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The golden setups look up every producer of the manifest and at least one occupancy, so the case above checks all."""
    kinds = set()
    occupancies = 0
    for setup in ("household_heatpump_building_sizer", "household_heatpump_car_building_sizer"):
        found = prepared_keys(setup, 900, tmp_path / setup, monkeypatch)
        kinds |= {key.artifact_kind for key in found["producers"]}
        occupancies += len(found["occupancy"])
    assert kinds == set(manifest_module.PRODUCERS) and occupancies


# --- the manifest -----------------------------------------------------------------------------------------------------


@pytest.mark.base
def test_the_manifest_names_every_producer_on_the_key_scheme() -> None:
    """Every artifact kind HiSim declares has its producer in the manifest, so a new producer cannot be missed."""
    declared = set()
    for path in (REPOSITORY / "hisim").rglob("*.py"):
        declared |= set(re.findall(r'ARTIFACT_KIND(?:\s*:\s*[\w\[\]]+)?\s*=\s*"([^"]+)"', path.read_text(encoding="utf-8")))
    assert declared == set(manifest_module.PRODUCERS)


@pytest.mark.base
def test_the_embedded_manifest_is_this_environments(implementation: Any) -> None:
    """The fingerprints an implementation carries are the ones Python computes here: the Rust module was built with this
    environment's manifest."""
    assert implementation.producer_manifest() == cache_keys.producer_manifest()


# --- generated values -------------------------------------------------------------------------------------------------

#: Characters a key's strings rarely hold: JSON's escapes, controls, non-ASCII in and beyond the basic plane.
UNUSUAL_CHARACTERS = '"\\/\b\f\n\r\t\x00\x01\x1f\x7féü  ퟿￿\U0001f600\U0010ffff'

#: Floats a key rarely holds, beside the ones drawn from random bits.
UNUSUAL_FLOATS = [0.0, -0.0, 5e-324, -5e-324, 1.7976931348623157e308, 1e-7, 1e-5, 1e16, 1e17, 0.1, 0.30000000000000004, 123456789.12345679,
                  2.5e-05, 1e22, 1e21, 100.0, 4.35, 1.0]


def generated_float(rng: random.Random) -> float:
    """A finite float: one of the unusual ones, a short decimal, or random bits."""
    choice = rng.random()
    if choice < 0.25:
        return rng.choice(UNUSUAL_FLOATS)
    if choice < 0.5:
        return round(rng.uniform(-1e4, 1e4), rng.randint(0, 6))
    while True:
        value: float = struct.unpack("<d", struct.pack("<Q", rng.getrandbits(64)))[0]
        if math.isfinite(value):
            return value


def generated_string(rng: random.Random) -> str:
    """A string of ASCII letters and unusual characters."""
    return "".join(rng.choice(UNUSUAL_CHARACTERS) if rng.random() < 0.3 else rng.choice("abcXYZ_ 09.:") for _ in range(rng.randint(0, 12)))


def generated_value(rng: random.Random, depth: int = 0) -> Any:
    """A JSON value a key could hold, nested up to four levels."""
    kind = rng.randint(0, 8 if depth < 4 else 5)
    value: Any = None
    if kind == 1:
        value = rng.random() < 0.5
    elif kind == 2:
        value = rng.choice([0, -1, 1, 2**31, -(2**31), 2**53, -(2**53), 2**63 - 1, -(2**63), rng.randint(-10**6, 10**6)])
    elif kind == 3:
        value = generated_float(rng)
    elif kind in (4, 5):
        value = generated_string(rng)
    elif kind == 6:
        value = [generated_value(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    elif kind > 6:
        value = {generated_string(rng): generated_value(rng, depth + 1) for _ in range(rng.randint(0, 5))}
    return value


@pytest.mark.base
@pytest.mark.parametrize("seed", range(20))
def test_generated_values_render_as_python_renders_them(implementation: Any, seed: int) -> None:
    """Canonical JSON and the legacy ``to_json`` form of generated values agree with Python's ``json.dumps``."""
    rng = random.Random(seed)
    for _ in range(25):
        value = {generated_string(rng): generated_value(rng) for _ in range(rng.randint(1, 6))}
        text = json.dumps(value, indent=rng.choice([None, 1, 4]))
        assert implementation.canonical_json(text) == json.dumps(value, sort_keys=True, separators=(",", ":")), text
        assert implementation.legacy_json(text) == json.dumps(value), text


@pytest.mark.base
@pytest.mark.parametrize("text", ['{"a": NaN}', '{"a": [1, Infinity]}', '{"a": -Infinity}', "{", '{"a": 1} x'])
def test_a_dto_without_a_canonical_form_is_refused(implementation: Any, text: str) -> None:
    """A non-finite number or text that is not one JSON value has no canonical form: a ValueError, not a key."""
    with pytest.raises(ValueError):
        implementation.canonical_json(text)


@pytest.mark.base
def test_a_kind_the_manifest_does_not_name_is_refused(implementation: Any) -> None:
    """A key for a producer the build did not fingerprint is refused, naming the kind."""
    with pytest.raises(ValueError, match="no_such_producer"):
        implementation.producer_key("no_such_producer", "{}")


@pytest.mark.base
@pytest.mark.parametrize("year", [2019, 2021, 2024])
def test_an_occupancy_key_follows_the_run_year(implementation: Any, year: int) -> None:
    """The occupancy's key names the calendar year the generator simulates, ending on 1 January of the next."""
    material, digest = implementation.lpg_minute_profile_key('{"name": "UTSPConnector", "guid": ""}', year)
    assert material.endswith(f":lpg_request={year}-01-01..{year + 1}-01-01")
    assert (material, digest) == cache_keys.lpg_minute_profile_key('{"name": "UTSPConnector", "guid": ""}', year)
