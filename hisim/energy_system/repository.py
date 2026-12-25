"""The names and the place of the committed JSON Schemas.

They stand in a module of their own so that the command line can name them without importing the component library.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar


class RepositoryLayout:
    """The committed JSON Schemas of energy-system and assembly files."""

    #: Committed filename of the energy-system JSON Schema inside ``hisim/``.
    ENERGY_SYSTEM_SCHEMA_FILENAME: ClassVar[str] = "energy_system_v3.schema.json"

    #: Committed filename of the assembly JSON Schema, written beside the energy-system schema.
    ASSEMBLY_SCHEMA_FILENAME: ClassVar[str] = "assembly_v4.schema.json"

    @classmethod
    def default_schema_path(cls) -> Path:
        """Returns the path of the committed energy-system JSON Schema inside this package.

        Returns:
            ``hisim/energy_system_v3.schema.json``, derived from this module's own location.
        """
        return Path(__file__).resolve().parents[1] / cls.ENERGY_SYSTEM_SCHEMA_FILENAME
