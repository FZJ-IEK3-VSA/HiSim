"""Process-wide stamp-validated cache for loaded RenoVisor base energy-system models."""

from pathlib import Path
from typing import Dict, Tuple

from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.model import EnergySystemFile

#: The loaded base files by path, with the ``(mtime_ns, size)`` stamp each was loaded at, so a
#: changed file is loaded again and replaces its old entry. Each caller receives a deep copy so no
#: translation can share mutable nested configuration with another.
_BASE_MODELS: Dict[str, Tuple[Tuple[int, int], EnergySystemFile]] = {}


def load_base_model(path: Path) -> EnergySystemFile:
    """Return the base energy-system file at *path*, loading it once per file stamp.

    The loaded model is frozen and the translator only reads the base; the copy handed out keeps
    nested configuration mappings independent between translations. A missing or unreadable file
    goes through ``load_energy_system`` so its ``EnergySystemFormatError`` (EF-03) is the error
    the caller sees, not a raw ``stat`` OSError.
    """
    try:
        status = path.stat()
    except OSError:
        return load_energy_system(path).model_copy(deep=True)
    stamp = (status.st_mtime_ns, status.st_size)
    cached = _BASE_MODELS.get(str(path))
    if cached is None or cached[0] != stamp:
        cached = (stamp, load_energy_system(path))
        _BASE_MODELS[str(path)] = cached
    return cached[1].model_copy(deep=True)
