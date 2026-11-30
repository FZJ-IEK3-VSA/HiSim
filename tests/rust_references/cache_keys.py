"""The cache keys a run without Python computes, stated in Python: the reference of ``hisim_rust_cache``'s key functions.

D19 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md`` (bead 4fhq.60): a run without Python finds a prepared
series by its cache key. The build embeds every producer's fingerprints (:mod:`hisim.rust_engine.producer_manifest`);
the run computes the DTO's canonical JSON and the digest. The LoadProfileGenerator connector keeps its legacy key, the
``to_json`` of its configuration's key view followed by what its entries hold. Each function here takes and gives
text, as the Rust module does, and is computed with the code the components use, so the harness
(``tests/test_rust_cache_keys.py``) can check this reference against the components and the Rust module against both:

- :func:`producer_manifest`: the fingerprints by artifact kind;
- :func:`canonical_json`: a DTO's JSON in :class:`hisim.caching.keys.CanonicalJson`'s form (keys sorted, no spaces,
  Python's float repr, non-ASCII escaped), from the same JSON in any formatting and key order;
- :func:`producer_key`: a producer's key material and its digest, :attr:`CacheKey.material` and :attr:`CacheKey.digest`;
- :func:`legacy_json`: a value's JSON as ``dataclasses_json``'s ``to_json`` writes it (``json.dumps``' default
  separators, keys in their order, non-ASCII escaped), from the same JSON in any formatting;
- :func:`lpg_minute_profile_key`: the occupancy's key material
  (:meth:`UtspLpgConnector.minute_profile_key_material`) and the digest in its entry's file name.
"""

import collections
import json
from typing import Any, Dict, Tuple

from hisim.caching.keys import CacheKey
from hisim.caching.local import CacheEntryMetadata
from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnector
from hisim.rust_engine import producer_manifest as manifest_module
from hisim.simulationparameters import SimulationParameters


def producer_manifest() -> Dict[str, Dict[str, str]]:
    """Every producer's ``code_fingerprint`` and ``third_party_fingerprint`` by artifact kind, as the build embeds them."""
    return {kind: {"code_fingerprint": entry["code_fingerprint"], "third_party_fingerprint": entry["third_party_fingerprint"]}
            for kind, entry in manifest_module.manifest().items()}


def canonical_json(dto_text: str) -> str:
    """The canonical JSON of a DTO given as JSON text.

    Raises:
        ValueError: If the text is not JSON, or holds a non-finite number (``NaN``, ``Infinity``), which has no
            canonical form.
    """

    def refuse(token: str) -> float:
        raise ValueError(f"The DTO holds the non-finite number {token}, which has no canonical JSON form.")

    return json.dumps(json.loads(dto_text, parse_constant=refuse), sort_keys=True, separators=(",", ":"))


def producer_key(kind: str, dto_text: str) -> Tuple[str, str]:
    """A producer's key material and digest: its kind, its two fingerprints from the manifest and the DTO's canonical JSON.

    Raises:
        ValueError: If the kind is not one the manifest names, or the DTO has no canonical form.
    """
    entries = producer_manifest()
    if kind not in entries:
        raise ValueError(f"The producer manifest names no artifact kind {kind!r}; it names {sorted(entries)}.")
    key = CacheKey(artifact_kind=kind, code_fingerprint=entries[kind]["code_fingerprint"],
                   third_party_fingerprint=entries[kind]["third_party_fingerprint"], dto_json=canonical_json(dto_text))
    return key.material, key.digest


def legacy_json(value_text: str) -> str:
    """The JSON of a value as ``dataclasses_json``'s ``to_json`` writes it: keys in the order the text gives them."""
    value: Any = json.loads(value_text, object_pairs_hook=collections.OrderedDict)
    return json.dumps(value)


def lpg_minute_profile_key(view_text: str, year: int) -> Tuple[str, str]:
    """The occupancy's key material for a configuration's key view (given as JSON text) and a run in ``year``, and its
    entry's digest (the ``<sha256>`` of ``<component name>_<sha256>.cache``).

    ``view_text`` is ``UtspLpgConnectorConfig.cache_key_view().to_json()``, in any formatting with its keys in order.
    """
    days = UtspLpgConnector.lpg_request_days(SimulationParameters.full_year(year=year, seconds_per_timestep=60))
    material = (legacy_json(view_text) + f":{UtspLpgConnector.MINUTE_PROFILE_CACHE_CONTENT}:version="
                f"{UtspLpgConnector.MINUTE_PROFILE_CACHE_VERSION}:lpg_request=" + "..".join(days))
    return material, CacheEntryMetadata.hash_of(material)
