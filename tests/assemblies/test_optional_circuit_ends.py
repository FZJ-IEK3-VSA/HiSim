"""Tests for optional provided circuit ends (D20), split from ``test_assembly_crossing.py``."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

import pytest

from hisim.energy_system.assemblies.record import ImportRecord, PortRecord
from hisim.energy_system.errors import EnergySystemAssemblyError
from hisim.energy_system.model import DefaultInputs
from tests.assemblies.helpers import EMPTY_CONTRACT, Library, Mocks, expand_text, site


def ports(record: ImportRecord, reference: str) -> Dict[str, PortRecord]:
    """Return the port records of one import reference, keyed by port name."""
    return {port.port: port for port in record.instance(reference).ports}


def refusal(text: str, library: Library) -> str:
    """Expand an energy system that must be refused and return its message."""
    with pytest.raises(EnergySystemAssemblyError) as error:
        expand_text(text, library.resolver())
    return str(error.value)


def optional_solar_library(directory: Path) -> Library:
    """Inline mocks for the D20 optional provided circuit end: an offering tank, a required collector and another circuit."""
    library = Library(directory)
    library.add(
        "test/solar_offer",
        f"""\
        schema_version: 6
        kind: assembly
        name: test/solar_offer
        description: A tank offering an optional solar circuit end.
        components:
          Tank: {{class: {Mocks.CLASSES}.MockCylinder, preset: standard, inputs: [{{$port: solar_dhw}}]}}
        interface:
          provides:
            solar_dhw: {{circuit: solar_dhw, member: Tank, optional: true}}
        {EMPTY_CONTRACT}""",
    )
    library.add(
        "test/solar_end",
        f"""\
        schema_version: 6
        kind: assembly
        name: test/solar_end
        description: A collector needing the solar circuit's other end.
        components:
          Collector: {{class: {Mocks.CLASSES}.MockBoiler, preset: condensing, inputs: [{{$port: solar_dhw}}]}}
        interface:
          needs:
            solar_dhw: {{circuit: solar_dhw, member: Collector}}
        {EMPTY_CONTRACT}""",
    )
    library.add(
        "test/dhw_end",
        f"""\
        schema_version: 6
        kind: assembly
        name: test/dhw_end
        description: A boiler at a dhw circuit end, incompatible with solar_dhw.
        components:
          Other: {{class: {Mocks.CLASSES}.MockBoiler, preset: condensing, inputs: [{{$port: dhw}}]}}
        interface:
          needs:
            dhw: {{circuit: dhw, member: Other, optional: true}}
        {EMPTY_CONTRACT}""",
    )
    return library


@pytest.mark.assemblies
def test_an_optional_provided_circuit_end_without_a_partner_is_recorded_unused(tmp_path: Path) -> None:
    """Verify an optional provided circuit end with no candidate is recorded unused and lowers nothing (D20)."""
    library = optional_solar_library(tmp_path)
    model, record = expand_text(site(imports="tank: {assembly: test/solar_offer}"), library.resolver())
    port = ports(record, "tank")["solar_dhw"]
    assert (port.decision, port.verb, port.partner, port.lowered_to) == ("not bound: unused", "", "", ())
    assert model.components["tank-Tank"].inputs == ()


@pytest.mark.assemblies
@pytest.mark.parametrize("verb", ["bind", "optional-bind"])
def test_an_optional_provided_circuit_end_honours_a_written_binding_verb(verb: str, tmp_path: Path) -> None:
    """Catches a written bind or optional-bind on an optional provided circuit end being skipped as unused."""
    library = optional_solar_library(tmp_path)
    text = site(imports=f"tank: {{assembly: test/solar_offer, {verb}: {{solar_dhw: sun}}}}\nsun: {{assembly: test/solar_end}}")
    model, record = expand_text(text, library.resolver())
    port = ports(record, "tank")["solar_dhw"]
    lowered = ("tank-Tank.inputs: sun-Collector", "sun-Collector.inputs: tank-Tank")
    assert (port.decision, port.verb, port.partner, port.lowered_to) == ("bound", verb, "sun.solar_dhw", lowered)
    assert model.components["tank-Tank"].inputs == (DefaultInputs(source="sun-Collector"),)
    assert model.components["sun-Collector"].inputs == (DefaultInputs(source="tank-Tank"),)


@pytest.mark.assemblies
def test_an_optional_provided_circuit_end_honours_none(tmp_path: Path) -> None:
    """Catches none being skipped on an optional provided circuit end, leaving it marked unused instead of declined."""
    library = optional_solar_library(tmp_path)
    model, record = expand_text(
        site(imports="tank: {assembly: test/solar_offer, none: [solar_dhw]}"), library.resolver()
    )
    port = ports(record, "tank")["solar_dhw"]
    assert (port.decision, port.verb, port.partner, port.lowered_to) == ("declined", "none", "", ())
    assert model.components["tank-Tank"].inputs == ()


@pytest.mark.assemblies
def test_an_optional_provided_circuit_end_refuses_a_written_target_of_another_circuit(tmp_path: Path) -> None:
    """Catches an optional provided circuit end binding an end of another circuit: the circuit name is the medium."""
    library = optional_solar_library(tmp_path)
    text = site(imports="tank: {assembly: test/solar_offer, bind: {solar_dhw: other}}\nother: {assembly: test/dhw_end}")
    message = refusal(text, library)
    assert "EF-7K at import 'tank'" in message
    assert "the circuit end 'solar_dhw' (circuit solar_dhw)" in message
    assert "the circuit dhw ('dhw')" in message


@pytest.mark.assemblies
def test_an_optional_provided_circuit_end_records_a_later_join_in_either_import_order(tmp_path: Path) -> None:
    """Catches a later required end joining an offer whose stored record stays 'not bound: unused'."""
    library = optional_solar_library(tmp_path)
    lowered = ("sun-Collector.inputs: tank-Tank", "tank-Tank.inputs: sun-Collector")
    records = []
    for ordering in (
        "tank: {assembly: test/solar_offer}\nsun: {assembly: test/solar_end}",
        "sun: {assembly: test/solar_end}\ntank: {assembly: test/solar_offer}",
    ):
        model, record = expand_text(site(imports=ordering), library.resolver())
        tank, sun = ports(record, "tank")["solar_dhw"], ports(record, "sun")["solar_dhw"]
        assert (tank.decision, tank.verb, tank.partner, tank.lowered_to) == (
            "bound",
            "joined by sun.solar_dhw",
            "sun.solar_dhw",
            lowered,
        )
        assert (sun.decision, sun.verb, sun.partner, sun.lowered_to) == ("bound", "default", "tank.solar_dhw", lowered)
        assert model.components["tank-Tank"].inputs == (DefaultInputs(source="sun-Collector"),)
        records.append((tank, sun))
    assert records[0] == records[1]


@pytest.mark.assemblies
def test_two_optional_provided_circuit_ends_without_a_needer_stay_unused(tmp_path: Path) -> None:
    """Catches two optional provided circuit ends pairing with each other or refusing as ambiguous."""
    library = optional_solar_library(tmp_path)
    text = site(imports="tank_a: {assembly: test/solar_offer}\ntank_b: {assembly: test/solar_offer}")
    model, record = expand_text(text, library.resolver())
    for ref in ("tank_a", "tank_b"):
        port = ports(record, ref)["solar_dhw"]
        assert (port.decision, port.verb, port.partner, port.lowered_to) == ("not bound: unused", "", "", ())
    assert model.components["tank_a-Tank"].inputs == ()
    assert model.components["tank_b-Tank"].inputs == ()


@pytest.mark.assemblies
def test_a_declined_optional_offer_cannot_satisfy_a_required_circuit_end(tmp_path: Path) -> None:
    """Catches a required circuit end joining an optional offer that was explicitly declined with none."""
    library = optional_solar_library(tmp_path)
    text = site(imports="tank: {assembly: test/solar_offer, none: [solar_dhw]}\nsun: {assembly: test/solar_end}")
    message = refusal(text, library)
    assert "EF-7A at import 'sun'" in message
