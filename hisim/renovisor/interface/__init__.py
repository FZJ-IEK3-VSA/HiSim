"""The interface bundle: the specs and schemas of the interfaces HiSim owns, shipped with every image.

The backend serves each file of this directory per engine version, so a spec and its schema always
describe what the image beside them writes (owner decision of 2026-12-05). The bundle's ``README.md``
lists the files. Today it holds two interfaces, each with its spec, core page, JSON Schema and worked
example: the refurbishment-variants document, and the input lists of economics_result.json and result.json
(``cost-inputs.*``, with the name tables their labels are built from). The specs HiSim shares with other
parties move here under hisim-renovisor-translator-epc.31.

Reading the files::

    from hisim.renovisor.interface import InterfaceFiles
    schema = InterfaceFiles.variants_schema()     # parsed refurbishment-variants.schema.json
    example = InterfaceFiles.variants_example()   # parsed refurbishment-variants.example.json
    schema = InterfaceFiles.cost_inputs_schema()  # parsed cost-inputs.schema.json
"""

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, cast


class InterfaceFiles:
    """Locates and parses the files of the interface bundle.

    Every accessor reads the file beside this module. Nothing is cached, because the files are small
    and a cache would hide an edit made during a long test session.
    """

    #: The directory holding the bundle: the directory of this module.
    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent

    #: The refurbishment-variants document's JSON Schema and its worked example.
    VARIANTS_SCHEMA_FILENAME: ClassVar[str] = "refurbishment-variants.schema.json"
    VARIANTS_EXAMPLE_FILENAME: ClassVar[str] = "refurbishment-variants.example.json"
    #: The input lists' JSON Schema, their worked example and the name tables their labels are built from.
    COST_INPUTS_SCHEMA_FILENAME: ClassVar[str] = "cost-inputs.schema.json"
    COST_INPUTS_EXAMPLE_FILENAME: ClassVar[str] = "cost-inputs.example.json"
    COST_INPUT_NAMES_FILENAME: ClassVar[str] = "cost-input-names.json"

    @classmethod
    def path(cls, filename: str) -> Path:
        """Return the absolute path of one bundle file by its file name, one of the ``*_FILENAME`` attributes."""
        return cls.DIRECTORY / filename

    @classmethod
    def _load_json(cls, filename: str) -> Dict[str, Any]:
        """Parse one JSON file of the bundle."""
        with cls.path(filename).open(encoding="utf-8") as handle:
            return cast(Dict[str, Any], json.load(handle))

    @classmethod
    def variants_schema(cls) -> Dict[str, Any]:
        """Return the parsed ``refurbishment-variants.schema.json``, which every variants document is validated against."""
        return cls._load_json(cls.VARIANTS_SCHEMA_FILENAME)

    @classmethod
    def variants_example(cls) -> Dict[str, Any]:
        """Return the parsed ``refurbishment-variants.example.json``: two bands of the document, as the generator writes them."""
        return cls._load_json(cls.VARIANTS_EXAMPLE_FILENAME)

    @classmethod
    def cost_inputs_schema(cls) -> Dict[str, Any]:
        """Return the parsed ``cost-inputs.schema.json``: `input_values`, `input_sources` and `value_inputs` of both documents."""
        return cls._load_json(cls.COST_INPUTS_SCHEMA_FILENAME)

    @classmethod
    def cost_inputs_example(cls) -> Dict[str, Any]:
        """Return the parsed ``cost-inputs.example.json``: an excerpt of each document of one priced RenoVisor plan."""
        return cls._load_json(cls.COST_INPUTS_EXAMPLE_FILENAME)

    @classmethod
    def cost_input_names(cls) -> Dict[str, Any]:
        """Return the parsed ``cost-input-names.json``: the English name tables every input label is built from."""
        return cls._load_json(cls.COST_INPUT_NAMES_FILENAME)
