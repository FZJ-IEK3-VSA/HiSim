"""The producer manifest a run without Python finds its prepared data with (D19 of the engine spec, bead 4fhq.60).

A producer's cache key is ``sha256(kind : code fingerprint : third-party fingerprint : DTO JSON)``
(:class:`hisim.caching.keys.CacheKey`). The two fingerprints hash the producer's Python import closure and pin the
library versions installed beside it, which a process without Python cannot compute. The build computes them here, in
the environment it ships, and embeds the result in the Rust binary; Rust then computes the DTO's canonical JSON and
the digest itself, so a binary matches exactly the entries the Python of its own build would write. No copy is
committed: the third-party fingerprint depends on the installed versions (``numpy`` is not pinned), so only the build's
own environment can state it.

Run it where the binary is built and point the build at its output::

    python -m hisim.rust_engine.producer_manifest > /tmp/producer_manifest.json
    HISIM_PRODUCER_MANIFEST=/tmp/producer_manifest.json maturin build ...

For example ``{"pv_series": {"producer_module": "hisim.components.generic_pv_system.calculation",
"code_fingerprint": "3f...", "third_party_fingerprint": "numpy==2.3.1;pandas==3.1.0;pvlib==0.13.0;python==3.11"}}``.
"""

import functools
import importlib
import json
from types import ModuleType
from typing import Dict, Tuple

from hisim.caching.keys import Fingerprints, ImportClosure, ProducerLayering

#: Every producer on the cache-key scheme: the module its key fingerprints (the module
#: :meth:`hisim.caching.keys.CacheKey.for_producer` is called with) and the dotted path of its artifact kind within it.
#: Named by string: this module fingerprints the producers' code and does not call it, so it loads them by name, as a
#: registry of the module graph may (``system_docs/module_graph.yaml``).
PRODUCER_MODULES: Tuple[Tuple[str, str], ...] = (
    ("hisim.components.weather.calculation", "ARTIFACT_KIND"),
    ("hisim.components.generic_pv_system.calculation", "ARTIFACT_KIND"),
    ("hisim.components.building.solar_gains", "ARTIFACT_KIND"),
    ("hisim.components.generic_car_profile", "CarProfileInputs.ARTIFACT_KIND"),
)


@functools.lru_cache(maxsize=None)
def producers() -> Dict[str, ModuleType]:
    """Every producer on the cache-key scheme, by its artifact kind, with the module its key fingerprints."""
    result: Dict[str, ModuleType] = {}
    for module_name, kind_path in PRODUCER_MODULES:
        module = importlib.import_module(module_name)
        kind: object = module
        for attribute in kind_path.split("."):
            kind = getattr(kind, attribute)
        result[str(kind)] = module
    return result


def fingerprints(module: ModuleType) -> Tuple[str, str]:
    """The code and the third-party fingerprint of one producer module, as its keys carry them."""
    closure = ImportClosure.of(module)
    ProducerLayering.check(closure)
    return Fingerprints.code(closure), Fingerprints.third_party(closure)


def manifest() -> Dict[str, Dict[str, str]]:
    """Every producer's fingerprints in this environment, by artifact kind."""
    entries = {}
    for kind, module in producers().items():
        code, third_party = fingerprints(module)
        entries[kind] = {"producer_module": module.__name__, "code_fingerprint": code, "third_party_fingerprint": third_party}
    return entries


def main() -> None:
    """Print the manifest as JSON, for the build to embed."""
    print(json.dumps(manifest(), indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
