"""T-MISSING and the request paths of schema version 2: where a value lives, and what the request cannot say.

:class:`InventoryPaths` spells every request path the translator, the problem list and the mapping
report name, so its methods are pinned here with the paths they return. :class:`MissingFromContract`
lists the inputs v1 carried and the vendored contract does not: every mapping report carries one
``defaulted`` line per input, flagged ``missing_from_contract``, and each entry's counterpart -- where
the input would fit in the contract -- must still be absent from the vendored contract. When the
contract grows one, the test fails with "remove from the missing list", so the list shrinks only by
the contract growing.
"""

import copy
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional

import pytest

from hisim.renovisor.apply import apply
from hisim.renovisor.capabilities import SchemaLeaves
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.inventory import InventoryPaths, MissingFromContract, MissingInput
from hisim.renovisor.request import CatalogueTable, Request
from hisim.renovisor.translate import TranslatedSystem, Translator
from hisim.renovisor.vocabulary import ReportStatus, ThermalElement
from hisim.renovisor.whitelist import Whitelist


def translate(document: Mapping[str, Any]) -> TranslatedSystem:
    """Validate, apply and translate one request document over the recorded twins."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    return Translator(Path(__file__).resolve().parents[2] / "energy_systems", whitelist).translate(request, applied)


@pytest.mark.base
class TestInventoryPaths:
    """Every path is spelled from the request root, in the problem list's and the report's spelling."""

    def test_an_occurrence_and_its_option_are_under_already_performed_measures(self) -> None:
        """``heating_system`` and its ``type_of_system`` are one step and two steps below the occurrences."""
        assert InventoryPaths.occurrence("heating_system") == "home_inventory.already_performed_measures.heating_system"
        assert InventoryPaths.occurrence_option("heating_system", "type_of_system") == (
            "home_inventory.already_performed_measures.heating_system.type_of_system"
        )

    @pytest.mark.parametrize(
        "element, field_name, path",
        [
            (ThermalElement.WINDOW, "u_value_in_watt_per_m2_per_kelvin", "home_inventory.already_performed_measures.windows.u_value_in_watt_per_m2_per_kelvin"),
            (ThermalElement.DOOR, "installation_year", "home_inventory.already_performed_measures.external_doors.installation_year"),
            (ThermalElement.WINDOW, "area_in_m2", "home_inventory.building_config.envelope_details.window.area_in_m2"),
            (ThermalElement.DOOR, "area_in_m2", "home_inventory.building_config.envelope_details.door.area_in_m2"),
            (ThermalElement.FACADE, "u_value_in_watt_per_m2_per_kelvin", "home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin"),
            (ThermalElement.ROOF, "installation_year", "home_inventory.building_config.envelope_details.roof.installation_year"),
        ],
    )
    def test_an_elements_field_is_where_the_contract_keeps_it(self, element: ThermalElement, field_name: str, path: str) -> None:
        """An opening's fields are options of its occurrence but for its area; the other elements' are in their envelope blocks."""
        assert InventoryPaths.element_field(element, field_name) == path

    def test_every_element_has_an_envelope_block_and_every_opening_an_occurrence(self) -> None:
        """The two tables cover the five elements and the two openings, by the contract's names."""
        assert set(InventoryPaths.ENVELOPE_BLOCKS) == set(ThermalElement)
        assert InventoryPaths.OPENING_OCCURRENCES == {ThermalElement.WINDOW: "windows", ThermalElement.DOOR: "external_doors"}
        assert set(InventoryPaths.OPENING_OCCURRENCES.values()) <= set(CatalogueTable.ids())

    @pytest.mark.parametrize(
        "path, item",
        [
            ("home_inventory.already_performed_measures.heating_system.condition", "heating_system.condition"),
            ("home_inventory.already_performed_measures.photovoltaic_system.arrays[1].tilt_in_degree", "photovoltaic_system.arrays.tilt_in_degree"),
            ("home_inventory.already_performed_measures.windows", "windows"),
            ("home_inventory.building_config.general.construction_year", None),
            ("package.measures[0].options.material", None),
        ],
    )
    def test_a_stage_zero_path_is_the_measure_item_the_not_implemented_list_reads(self, path: str, item: Optional[str]) -> None:
        """A building's occurrence takes the list's ``measure:`` entries, a record's index dropped; any other path takes none."""
        assert InventoryPaths.measure_item(path) == item

    def test_a_package_measure_is_spelled_by_its_position(self) -> None:
        """``package.measures[2]``, the problem list's and the report's spelling of the third measure."""
        assert InventoryPaths.package_measure(2) == "package.measures[2]"

    def test_every_spelled_inventory_path_is_a_leaf_or_a_block_of_the_resolved_document(self) -> None:
        """A path the contract moved would name nothing; each constant has to resolve in the vendored inventory document."""
        for name in (
            "COUNTRY", "POSTCODE", "TABULA_BUILDING_TYPE", "CONSTRUCTION_YEAR", "CONDITIONED_FLOOR_AREA", "NUMBER_OF_APARTMENTS",
            "NUMBER_OF_STOREYS", "RETROFIT_STATUS", "ROOF_SHAPE", "RESIDENTS", "TRAVEL_ROUTE_SET",
            "CARS", "MEASURES", "GENERAL", "ENVELOPE", "LOCATION",
        ):
            path = getattr(InventoryPaths, name)
            assert path.startswith(f"{InventoryPaths.ROOT}."), name
            assert TestTheMissingInputs.in_inventory(path[len(InventoryPaths.ROOT) + 1:]), name


@pytest.mark.base
class TestTheMissingInputs:
    """T-MISSING: the nine inputs the contract lacks, in every mapping report, and only while it lacks them."""

    #: The request documents every report is checked over: the mockup with its package, its baseline, and
    #: a heat-pump house with its own array.
    VARIANTS: ClassVar[List[str]] = ["package", "baseline", "heat pump house"]

    @staticmethod
    def document(variant: str) -> Dict[str, Any]:
        """Return one of :attr:`VARIANTS` as a request document."""
        document = copy.deepcopy(ContractFiles.request_mockup())
        if variant != "package":
            document["package"]["measures"] = []
        if variant == "heat pump house":
            stated = document["home_inventory"]["already_performed_measures"]
            stated["heating_system"] = {"type_of_system": "air_source_heat_pump", "scop_en14825_w35": 4.5}
            stated["photovoltaic_system"] = {"arrays": [{"power_in_watt": 3000}]}
        return document

    @staticmethod
    def in_inventory(path: str) -> bool:
        """Return whether the resolved inventory document has a property at one path below ``home_inventory``.

        ``name[]`` steps into a list's records. Alternatives and references are merged as the probe set's
        walker merges them, so a property of any branch counts.
        """
        root = ContractFiles.resolved_inventory()
        node: Mapping[str, Any] = root["components"]["schemas"]["HomeInventoryFields"]
        for part in path.split("."):
            name, records = (part[:-2], True) if part.endswith("[]") else (part, False)
            properties = SchemaLeaves.properties(root, node)
            if name not in properties:
                return False
            node = properties[name]
            if records:
                merged = SchemaLeaves.merged(root, node)
                if not isinstance(merged.get("items"), Mapping):
                    return False
                node = merged["items"]
        return True

    def test_there_are_nine_inputs_each_once_and_in_a_contract_file_the_block_names(self) -> None:
        """Nine of §5's thirteen (four got a key with contract 7df3b02), each a v1 ``house.`` path of its own, missing from homeinventory.yaml or measures.yaml."""
        paths = [missing.path for missing in MissingFromContract.INPUTS]

        assert len(paths) == len(set(paths)) == 9
        assert all(path.startswith("house.") for path in paths)
        assert {missing.contract_file for missing in MissingFromContract.INPUTS} <= set(MissingFromContract.VERSION_FIELDS.values())

    @pytest.mark.parametrize("missing", MissingFromContract.INPUTS, ids=[missing.path for missing in MissingFromContract.INPUTS])
    def test_the_counterpart_is_still_absent_from_the_vendored_contract(self, missing: MissingInput) -> None:
        """A measure the catalogue lacks (and with it its inventory key), an option or a record field it lacks, or a property the inventory lacks."""
        counterpart = missing.counterpart
        measure_id, _, rest = counterpart.partition(".")
        option_name, _, field_name = rest.partition(".")
        if missing.contract_file == "measures.yaml" and not rest:
            present = measure_id in CatalogueTable.ids()
        elif missing.contract_file == "measures.yaml":
            option = CatalogueTable.option(measure_id, option_name)
            fields = {spec.name for spec in (option.fields or ())} if option is not None else set()
            present = option is not None and (not field_name or field_name in fields)
        else:
            present = self.in_inventory(counterpart)
        assert not present, f"{missing.path}: the contract now has {counterpart}; remove from the missing list"

    @pytest.mark.parametrize("variant", VARIANTS)
    def test_every_input_has_exactly_one_flagged_defaulted_line_in_every_report(self, variant: str) -> None:
        """The request cannot state them, so each report says each one's default, once, with the contract file and version."""
        rows = translate(self.document(variant)).report.to_json()["fields"]
        versions = ContractFiles.contract_versions()

        for missing in MissingFromContract.INPUTS:
            lines = [row for row in rows if row["path"] == missing.path]
            assert len(lines) == 1, missing.path
            (line,) = lines
            assert line[MissingFromContract.FLAG] is True
            assert line["status"] == ReportStatus.DEFAULTED.value
            assert line.get("value") == missing.value
            assert line["note"] == MissingFromContract.note_of(missing, versions)
        flagged = [row["path"] for row in rows if row.get(MissingFromContract.FLAG)]
        assert sorted(flagged) == sorted(missing.path for missing in MissingFromContract.INPUTS)

    def test_the_note_names_the_contract_file_and_its_version(self) -> None:
        """``Not in contract <hash> (<file>): <what HiSim does>``, the hash of the file the input would belong in."""
        versions = ContractFiles.contract_versions()
        measures_input = next(missing for missing in MissingFromContract.INPUTS if missing.contract_file == "measures.yaml")
        inventory_input = next(missing for missing in MissingFromContract.INPUTS if missing.contract_file == "homeinventory.yaml")

        assert MissingFromContract.note_of(measures_input, versions) == (
            f"Not in contract {versions['measures_version']} (measures.yaml): {measures_input.note}"
        )
        assert MissingFromContract.note_of(inventory_input, versions).startswith(
            f"Not in contract {versions['home_inventory_version']} (homeinventory.yaml): "
        )
