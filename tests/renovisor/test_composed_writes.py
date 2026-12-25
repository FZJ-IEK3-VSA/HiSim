"""The writes into a composed house: which import, parameter or assembly each lands in, and what no translation may change."""

import copy
from typing import Any, Callable, ClassVar, Dict, List

import pytest

from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.emitter import EnergySystemEmitter
from hisim.energy_system.model import EnergySystemFile
from hisim.renovisor.composer import AssemblyComposer, GeneratorBlueprints
from hisim.renovisor.result import ResultBuilder
from hisim.renovisor.roles import ComposedRoleTable, ProvenanceSpec, RoleWriter, SystemNames, WriteOrigin, WriteRole
from hisim.renovisor.translate_editor import Edit, EditKind, ImportRule, SystemEditor, TranslateError, default_assembly_resolver
from hisim.renovisor.vocabulary import HeatGenerator
from tests.renovisor.composed_houses import ComposedHouses
from tests.renovisor.test_translate import baseline, translate

pytestmark = pytest.mark.base


class Composed:
    """The houses the tests write into, by heat generator."""

    GAS: ClassVar[HeatGenerator] = HeatGenerator.CONDENSING_GAS_HEATING
    OIL: ClassVar[HeatGenerator] = HeatGenerator.CONVENTIONAL_OIL_HEATING

    #: Where the values the tests write come from; the writer only passes it on.
    PROVENANCE: ClassVar[ProvenanceSpec] = ProvenanceSpec(WriteOrigin.TRANSLATOR_CHOICE, {}, "a test writes it")

    @classmethod
    def document(cls, model: EnergySystemFile) -> Dict[str, Any]:
        """Return a model as the mapping its file would hold."""
        return copy.deepcopy(dict(EnergySystemEmitter.to_document(model)))


class OpenFile:
    """One house with a writer on it and the log of the edits made."""

    def __init__(self, generator: HeatGenerator, with_solar_thermal: bool = False) -> None:
        """Compose the house and start a writer over it."""
        self.edits: List[Edit] = []
        self.model = AssemblyComposer.compose(generator, with_solar_thermal)
        self.editor = SystemEditor(self.model)
        self.writer = RoleWriter(self.editor, SystemNames(generator=GeneratorBlueprints.of(generator).generator_component), self.edits)

    def write(self, role: WriteRole, value: Any) -> bool:
        """Write one value by its role."""
        return self.writer.write(role, value, source="request", note="note", provenance=Composed.PROVENANCE)


class TestTheWriterOnAComposedFile:
    """Every write lands in the import that owns the value, and the log names the place."""

    @pytest.mark.parametrize(("generator", "with_solar_thermal"), ComposedHouses.every_house())
    def test_the_names_and_the_generators_class_are_those_of_the_expanded_file(self, generator: HeatGenerator, with_solar_thermal: bool) -> None:
        """The addresses the translator reports exist in the file it runs, and the generator's class is the one that runs.

        Catches an address that fell behind a renamed import or member, whose costs and KPIs nobody would find.
        """
        opened = OpenFile(generator, with_solar_thermal)
        components = expand_imports(opened.model, default_assembly_resolver())[0].components
        names = opened.writer.names

        assert components[names.generator].class_path.rsplit(".", 1)[-1] == opened.writer.generator_class_name()
        assert {names.dhw_storage, names.pv, names.battery} <= set(components)
        assert (names.buffer_storage in components) == any(name.endswith("Buffer") for name in components)
        assert (names.solar_thermal in components) is with_solar_thermal

    def test_a_value_lands_in_its_import_parameter(self) -> None:
        """The boiler's output is a parameter of the import ``heating``, the array's azimuth one of its instance ``pv_system``."""
        opened = OpenFile(Composed.GAS)

        assert opened.write(WriteRole.HEATING_RATED_POWER, 15000.0) and opened.write(WriteRole.PV_AZIMUTH, 90.0)

        imports = opened.editor.build().imports
        assert imports["heating"].parameters["power_in_watt"] == 15000.0
        assert imports["pv"].instances is not None and imports["pv"].instances["pv_system"].parameters["azimuth_in_degree"] == 90.0
        assert [(edit.kind, edit.location) for edit in opened.edits] == [
            (EditKind.IMPORT_PARAMETER, "imports.heating.parameters.power_in_watt"),
            (EditKind.IMPORT_PARAMETER, "imports.pv.instances.pv_system.azimuth_in_degree"),
        ]
        assert [entry.field for entry in opened.writer.provenance()] == [edit.location for edit in opened.edits]

    def test_an_instance_the_file_does_not_have_is_refused(self) -> None:
        """A misspelled array does not become a second one.

        Catches a write that adds the instance it names.
        """
        with pytest.raises(TranslateError, match="'imports.pv.instances' has no 'pv_sytem'; it has pv_system"):
            OpenFile(Composed.GAS).editor.set_import_parameter("pv", "azimuth_in_degree", 90.0, instance_key="pv_sytem")

    def test_a_tank_of_lpg_reaches_the_gas_meter(self) -> None:
        """The gas connection's ``gas_supply`` becomes the meter's, which the cost engine bills by."""
        opened = OpenFile(Composed.GAS)

        assert opened.write(WriteRole.GAS_METER_SUPPLY, "LPG_TANK")

        expanded = expand_imports(opened.editor.build(), default_assembly_resolver())[0]
        assert expanded.components[opened.writer.names.gas_meter].config["gas_supply"] == "LPG_TANK"

    def test_a_file_without_the_import_is_not_written(self) -> None:
        """An oil house has no gas connection: the write says so and leaves no trace."""
        opened = OpenFile(Composed.OIL)

        assert not opened.write(WriteRole.GAS_METER_SUPPLY, "LPG_TANK")
        assert not opened.edits and not opened.writer.provenance()

    @pytest.mark.parametrize(
        "generator, boiler_type, assembly",
        [(Composed.GAS, "CONVENTIONAL", "heating/gas_conventional_boiler"), (Composed.OIL, "CONDENSING", "heating/oil_condensing_boiler")],
    )
    def test_another_type_of_boiler_is_another_assembly(self, generator: HeatGenerator, boiler_type: str, assembly: str) -> None:
        """The boiler that runs has the type asked for."""
        opened = OpenFile(generator)

        assert opened.write(WriteRole.HEATING_BOILER_TYPE, boiler_type)

        assert opened.editor.build().imports["heating"].assembly == assembly
        boiler = default_assembly_resolver().resolve(assembly, "a test").model.components["Boiler"].entry
        assert boiler_type in str(boiler.config.get("boiler_type", boiler.preset)).upper()

    def test_a_type_no_assembly_has_stops_the_translation(self) -> None:
        """A gas file's boiler is condensing already, so asking for that type again is a mistake of the translator."""
        with pytest.raises(KeyError):
            OpenFile(Composed.GAS).write(WriteRole.HEATING_BOILER_TYPE, "CONDENSING")

    def test_a_house_without_a_battery_has_no_energy_manager_and_nothing_that_binds_it(self) -> None:
        """The battery and its energy manager leave together, with every optional binding that names them; the file still expands."""
        opened = OpenFile(Composed.GAS)

        for role in (WriteRole.BATTERY_PRESENT, WriteRole.ENERGY_MANAGER_PRESENT):
            assert opened.writer.set_present(role, False, source="request", note="none", provenance=Composed.PROVENANCE) == "absent"

        model = opened.editor.build()
        assert not {"battery", "control"} & set(model.imports)
        entries: List[Any] = [*model.components.values(), *model.imports.values()]
        partners = [partner for entry in entries for partner in entry.verbs.optional_bind.values()]
        assert not [partner for partner in partners if partner.split(".")[0] in ("battery", "control")]
        assert "control-EMS" not in expand_imports(model, default_assembly_resolver())[0].components


class TestWhatATranslationMayNotChange:
    """The check of a translated composed file against its base file."""

    BASE: ClassVar[EnergySystemFile] = OpenFile(Composed.GAS).model

    CHANGES: ClassVar[Dict[str, Callable[[Dict[str, Any]], Any]]] = {
        "'components.Building.inputs'": lambda document: document["components"]["Building"]["inputs"].pop(),
        "'components.RoomThermostat.optional-bind'": lambda document: document["components"]["RoomThermostat"].pop("optional-bind"),
        "imports: it adds second": lambda document: document["imports"].update(second=document["imports"]["pv"]),
        "imports: it removes non-optional import(s) dhw": lambda document: document["imports"].pop("dhw"),
        "a battery needs the control import": lambda document: document["imports"].pop("control"),
        "'imports.heating.assembly'": lambda document: document["imports"]["heating"].update(assembly="heating/oil_boiler"),
        "imports.battery.instances: it adds second": lambda document: document["imports"]["battery"]["instances"].update(second={}),
        "'imports.dhw.bind'": lambda document: document["imports"]["dhw"].update(bind={"circuit": "heating.space_heating"}),
        "'imports.gas.parameters.supply': unknown": lambda document: document["imports"]["gas"].update(parameters={"supply": "LPG_TANK"}),
        "'imports.gas.parameters.gas_supply': value 'TANK' not in": lambda document: document["imports"]["gas"].update(
            parameters={"gas_supply": "TANK"}
        ),
        "'imports.dhw.parameters.volume_in_liter': value 4 outside": lambda document: document["imports"]["dhw"].update(
            parameters={"volume_in_liter": 4}
        ),
        "'imports.pv.instances.pv_system.tilt_in_degree': value 95 outside": lambda document: document["imports"]["pv"].update(
            instances={"pv_system": {"tilt_in_degree": 95}}
        ),
        "imports.battery.instances: it adds store": lambda document: document["imports"]["battery"].update(instances={"store": {}}),
        "imports.battery.instances: it removes battery": lambda document: document["imports"]["battery"].pop("instances"),
        "'imports.battery.instances.battery.installation_year'": lambda document: document["imports"]["battery"].update(
            instances={"battery": {"installation_year": 2020}}
        ),
    }

    @pytest.mark.parametrize("message", sorted(CHANGES))
    def test_a_forbidden_change_is_refused_and_named(self, message: str) -> None:
        """Each change alone stops the translation with a message that names the place."""
        base, translated = Composed.document(self.BASE), Composed.document(self.BASE)
        self.CHANGES[message](translated)

        with pytest.raises(TranslateError) as refused:
            ImportRule.check(base, translated)
        assert message in str(refused.value)

    def test_a_parameter_of_the_base_file_may_not_disappear(self) -> None:
        """A base file's cylinder of 200 l may be written with another volume, but not fall back to the assembly's own."""
        base, translated = Composed.document(self.BASE), Composed.document(self.BASE)
        base["imports"]["dhw"]["parameters"] = {"volume_in_liter": 200}

        with pytest.raises(TranslateError, match="'imports.dhw.parameters': it removes volume_in_liter"):
            ImportRule.check(base, translated)

    def test_a_parameter_of_an_instance_may_not_disappear(self) -> None:
        """A base file's battery of 5 kWh may be written with another capacity, but not fall back to the assembly's own."""
        base, translated = Composed.document(self.BASE), Composed.document(self.BASE)
        base["imports"]["battery"]["instances"] = {"battery": {"capacity_in_kwh": 5}}

        with pytest.raises(TranslateError, match="'imports.battery.instances.battery': it removes capacity_in_kwh"):
            ImportRule.check(base, translated)

    def test_translate_checks_the_document_it_wrote(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A translator that dates the electricity meter, which only the heating may be, is stopped by the translation itself.

        Catches a translation that no longer runs the check.
        """
        build = SystemEditor.build

        def with_a_dated_meter(editor: SystemEditor) -> EnergySystemFile:
            model = build(editor)
            return model.model_copy(update={"imports": {**model.imports, "grid": model.imports["grid"].model_copy(update={"installation_year": 1999})}})

        monkeypatch.setattr(SystemEditor, "build", with_a_dated_meter)

        with pytest.raises(TranslateError, match="'imports.grid.installation_year'"):
            translate(baseline())

    def test_what_the_translator_writes_is_allowed(self) -> None:
        """A house with another boiler, an LPG tank, an own U-value and neither array nor battery passes."""
        opened = OpenFile(Composed.GAS)
        opened.write(WriteRole.HEATING_BOILER_TYPE, "CONVENTIONAL")
        opened.write(WriteRole.HEATING_INSTALLATION_YEAR, 1998)
        opened.write(WriteRole.GAS_METER_SUPPLY, "LPG_TANK")
        opened.write(WriteRole.SITE_BUILDING_ROOF_U_VALUE, 0.2)
        for role in ComposedRoleTable.PRESENCE_IMPORTS:
            opened.writer.set_present(role, False, source="request", note="none", provenance=Composed.PROVENANCE)

        ImportRule.check(Composed.document(self.BASE), Composed.document(opened.editor.build()))


class TestTheComponentAddresses:
    """``result.json`` says where every component of an imported assembly belongs."""

    def test_an_arrays_address_in_its_parts(self) -> None:
        """The import, its instance, the member and the assembly, so nobody has to split the name."""
        expanded = expand_imports(OpenFile(Composed.GAS).model, default_assembly_resolver())[0]

        written = ResultBuilder.component_addresses(expanded)

        assert written["pv-pv_system-PVSystem"] == {
            "import": "pv", "instance": "pv_system", "path": [{"import": "pv", "instance": "pv_system"}], "member": "PVSystem", "assembly": "pv/array",
        }
        assert "Building" not in written
