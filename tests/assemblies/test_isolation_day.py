"""The day and the extra partners an assembly's test names, and a ``monotone`` entry whose KPI never moves."""

from __future__ import annotations

import dataclasses
import datetime
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Tuple

import jsonschema
import pytest
import yaml

from hisim import cli
from hisim.config import ConfigurationRefusedError
from hisim.energy_system.assemblies.model import MonotoneDeclaration, MonotoneDirection, TestContract
from hisim.energy_system.assemblies.reader import AssemblyReader
from hisim.energy_system.assemblies.resolver import AssemblyResolver, ResolvedAssembly
from hisim.energy_system.assemblies.schema import AssemblySchemaBuilder
from hisim.energy_system.errors import EnergySystemFormatError
from tests.assemblies import checks
from tests.assemblies.checks import AssemblyCheckFailure, SampleRefused, SweptSeries
from tests.assemblies.helpers import Mocks, Real
from tests.assemblies.isolation import SUBJECT, IsolationRun, isolation_document, one_day, run_isolation
from tests.assemblies.partners import TestPartnerMissingError, TestPartnerRegistry
from tests.assemblies.samples import ParameterSpace, deterministic_samples

pytestmark = pytest.mark.assemblies


def contract(block: str) -> TestContract:
    """The test contract of a minimal assembly whose ``tests:`` block starts with the given text."""
    text = (
        "schema_version: 6\nkind: assembly\nname: test/minimal\n"
        f"components:\n  Device: {{class: {Mocks.CLASSES}.MockWeather, preset: standard}}\n"
        f"tests: {{{block}bounds: [], monotone: []}}\n"
    )
    model, _lines = AssemblyReader.read_text(text, "test/minimal.assembly.yaml")
    assert model.tests is not None
    return model.tests


def with_tests(path: str, library: Path, **changes: Any) -> ResolvedAssembly:
    """An assembly of a library with some fields of its test contract replaced."""
    assembly = AssemblyResolver([library]).resolve(path, "test")
    assert assembly.model.tests is not None
    tests = assembly.model.tests.model_copy(update=changes)
    return dataclasses.replace(assembly, model=assembly.model.model_copy(update={"tests": tests}))


def heater(direction: MonotoneDirection) -> MonotoneDeclaration:
    """The entry the sweeps below evaluate: the heat of the mock heater over its power."""
    return MonotoneDeclaration(parameter="power_in_watt", kpi="Heater energy", member="Heater", direction=direction)


@pytest.mark.parametrize("day", ["2021-07-05", '"2021-07-05"'])
def test_a_test_block_names_its_day_and_partners(day: str) -> None:
    """The day reads with and without quotation marks, which YAML turns into a date and a text."""
    tests = contract(f"day: {day}, partners: [PVArray, HeatPump], ")
    assert tests.day == datetime.date(2021, 7, 5) and tests.partners == ("PVArray", "HeatPump")


def test_a_test_block_without_a_day_runs_on_the_first_of_january_beside_no_extra_partner() -> None:
    """The defaults of the two fields."""
    assert contract("").day == datetime.date(2021, 1, 1) and contract("").partners == ()


@pytest.mark.parametrize("day", ["5 July", "2021-7-5", '"2021-02-30"', "20210705", "2021-W27-1", "2021-07-05T12:00:00", "null"])
def test_a_day_in_another_form_is_refused_with_its_place(day: str) -> None:
    """Catches a mistyped day running on another day, or failing far from the line that holds it."""
    with pytest.raises(EnergySystemFormatError, match=r"tests\.day: expected a day of the calendar written as YYYY-MM-DD"):
        contract(f"day: {day}, ")


def test_a_day_the_calendar_lacks_is_refused_without_quotation_marks_too() -> None:
    """Catches the bare ``ValueError`` of the YAML loader, which makes a date of the text before the reader sees it."""
    with pytest.raises(EnergySystemFormatError, match="day is out of range for month"):
        contract("day: 2021-02-30, ")


def test_the_schema_an_editor_validates_against_knows_the_day_and_the_partners() -> None:
    """Catches an editor marking the fields of the energy manager's file as unknown, or accepting a day in words."""
    document = yaml.safe_load((Real.LIBRARY / "control" / "ems_self_consumption.assembly.yaml").read_text(encoding="utf-8"))
    schema = AssemblySchemaBuilder().build()
    jsonschema.validate(document, schema)
    document["tests"]["day"] = "15 March"
    with pytest.raises(jsonschema.ValidationError, match="15 March"):
        jsonschema.validate(document, schema)


def test_describe_shows_the_day_and_the_partners(capsys: pytest.CaptureFixture) -> None:
    """Catches ``describe`` hiding under which conditions the contract holds."""
    assert cli.main(["energy-system", "describe", "control/ems_self_consumption"]) == 0
    assert "  day       2021-03-15, beside PVArray, HeatPump, DHWStorage\n" in capsys.readouterr().out


def test_the_parameters_of_one_day_end_at_the_next_midnight() -> None:
    """Catches a day at the end of a month or a year ending on a date that does not exist."""
    parameters = one_day(datetime.date(2021, 12, 31))
    assert (parameters["start_date"], parameters["end_date"]) == ("2021-12-31T00:00:00", "2022-01-01T00:00:00")


def test_the_isolation_run_simulates_the_day_the_assembly_names(tmp_path: Path) -> None:
    """Catches the field being read and the run staying on 1 January."""
    assembly = with_tests("mock/variant_heater", Mocks.LIBRARY, day=datetime.date(2021, 7, 5))
    registry = TestPartnerRegistry.from_directories([Mocks.LIBRARY])
    values = ParameterSpace(assembly.model).defaults()
    run = run_isolation(assembly, values, registry, AssemblyResolver([Mocks.LIBRARY]), tmp_path / "run", "heater")
    checks.check_run(run)
    assert run.results is not None
    assert (str(run.results.index[0]), str(run.results.index[-1])) == ("2021-07-05 00:00:00", "2021-07-05 23:45:00")


def test_the_energy_manager_is_tested_beside_a_pv_array_and_a_heat_pump_whose_house_it_warms() -> None:
    """Catches the energy manager's test losing its surplus, its heat pump or the raise of the room's set point.

    The room thermostat reads the energy manager under test, as in the composed files, so that the raise reaches the
    heating. Without the two, every raise gives the same self-consumption of 0 kWh.
    """
    assembly = AssemblyResolver([Real.LIBRARY]).resolve("control/ems_self_consumption", "test")
    registry = TestPartnerRegistry.from_directories([Real.LIBRARY])
    components = isolation_document(assembly, ParameterSpace(assembly.model).defaults(), registry)["components"]
    assert {"PVArray", "HeatPump", "DHWStorage", "HeatDistributionSystem"} <= set(components)
    assert "EnergyManager" not in components
    assert components["RoomThermostat"]["optional-bind"] == {"temperature_modifier": SUBJECT}


def test_a_partner_no_registry_holds_is_refused_by_name() -> None:
    """Catches a mistyped partner being left out of the run without a word."""
    assembly = with_tests("control/ems_self_consumption", Real.LIBRARY, partners=("PVArray", "Batery"))
    registry = TestPartnerRegistry.from_directories([Real.LIBRARY])
    with pytest.raises(TestPartnerMissingError, match=r"'control/ems_self_consumption' names the partner 'Batery' under tests\.partners"):
        isolation_document(assembly, ParameterSpace(assembly.model).defaults(), registry)


@pytest.mark.parametrize(
    ("values", "flat"), [((0.0, 0.0, 0.0), True), ((0.0, 1e-12, 0.0), True), ((5.0,), True), ((0.0, 0.0, 0.1), False)]
)
def test_a_series_is_flat_when_no_value_differs_by_more_than_float_noise(values: Tuple[float, ...], flat: bool) -> None:
    """Catches the noise of a sum over a day counting as movement, or one moving point being overlooked."""
    assert SweptSeries(tuple(enumerate(values))).is_flat is flat


def test_a_statement_names_the_parameter_the_kpi_its_member_and_the_direction() -> None:
    """The text every message about a ``monotone`` entry carries."""
    assert checks.statement(heater(MonotoneDirection.INCREASING)) == "power_in_watt rises: Heater energy of Heater increasing"


class Sweeps:
    """Evaluates a ``monotone`` entry of ``mock/variant_heater`` on KPI values a test writes down, without a simulation."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, directory: Path, kpi_of: Callable[[int, int], float]) -> None:
        """Replace the KPI of a run by ``kpi_of(number of the sweep, number of the point)``."""
        self.assembly = with_tests("mock/variant_heater", Mocks.LIBRARY, day=datetime.date(2021, 7, 5))
        self.space = ParameterSpace(self.assembly.model)
        self.bases = [base for base in deterministic_samples(self.space) if base.values["power_in_watt"] == 2000.0][:3]
        self.directory = directory
        self.labels: List[str] = []
        monkeypatch.setattr(checks, "kpi_value", lambda run, *_: kpi_of(self.labels.index(run.label) // 4, self.labels.index(run.label) % 4))

    def run_point(self, index: int, values: Mapping[str, Any], label: str) -> IsolationRun:
        """A run without results, which only carries its label."""
        del index, values
        self.labels.append(label)
        return IsolationRun(label, "mock/variant_heater", self.directory / "none")

    def evaluate(self, direction: MonotoneDirection) -> int:
        """Evaluate the entry from the three bases and return how many sweeps that took."""
        checks.evaluate_declaration(self.run_point, self.space, self.bases, heater(direction))
        return len(self.labels) // 4


@pytest.mark.parametrize("direction", [MonotoneDirection.INCREASING, MonotoneDirection.DECREASING])
def test_an_entry_flat_from_every_base_fails_with_its_day_and_values(
    direction: MonotoneDirection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches an entry passing that would also pass with the sign of the physics reversed."""
    sweeps = Sweeps(monkeypatch, tmp_path, lambda number, point: float(number))
    with pytest.raises(AssemblyCheckFailure) as caught:
        sweeps.evaluate(direction)
    ids = [base.sample_id for base in sweeps.bases]
    assert len(set(ids)) == 3 and len(sweeps.labels) == 12
    message = str(caught.value)
    assert message.startswith(
        f"mock/variant_heater monotone power_in_watt rises: Heater energy of Heater {direction.value}: the KPI is the same "
        f"at every point of the sweep on 2021-07-05 from every base, so the entry tests nothing: {ids[0]} (0 at 500, "
    )
    assert f"; {ids[1]} (1 at 500, " in message and f"; {ids[2]} (2 at 500, " in message


def test_an_entry_that_moves_from_a_later_base_holds_and_ends_there(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A KPI may be at its limit from one base; the first base that moves it ends the search."""
    assert Sweeps(monkeypatch, tmp_path, lambda number, point: float(number * point)).evaluate(MonotoneDirection.INCREASING) == 2


def test_a_constant_entry_may_be_flat_and_takes_one_sweep(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the rule for a KPI that has to move being applied to one that must not."""
    assert Sweeps(monkeypatch, tmp_path, lambda number, point: 7.0).evaluate(MonotoneDirection.CONSTANT) == 1


def test_an_entry_moving_the_wrong_way_from_a_later_base_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the search for a moving base accepting any movement."""
    with pytest.raises(AssemblyCheckFailure, match="which is not decreasing"):
        Sweeps(monkeypatch, tmp_path, lambda number, point: float(number * point)).evaluate(MonotoneDirection.DECREASING)


def test_an_entry_refused_from_every_base_is_reported_as_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches a declaration nothing could be measured for passing in silence, or being called flat."""
    sweeps = Sweeps(monkeypatch, tmp_path, lambda number, point: 0.0)
    unrefused = sweeps.run_point

    def refused_point(index: int, values: Mapping[str, Any], label: str) -> IsolationRun:
        """A run whose component refused its configuration."""
        return dataclasses.replace(unrefused(index, values, label), error=ConfigurationRefusedError("too large"))

    with pytest.raises(SampleRefused, match=re.escape("a member refuses 4 of 4 points")):
        checks.evaluate_declaration(refused_point, sweeps.space, sweeps.bases, heater(MonotoneDirection.INCREASING))
    assert len(sweeps.labels) == 12


def test_the_sweep_of_a_simulated_heater_without_a_thermostat_over_its_set_point_fails(tmp_path: Path) -> None:
    """Catches the harness and its rule not fitting together: whole runs, on the day the assembly names.

    Without its thermostat the mock heater gives its power whatever the set temperature, so an entry claiming that its
    heat rises with the set temperature tests nothing from that base.
    """
    assembly = with_tests("mock/variant_heater", Mocks.LIBRARY, day=datetime.date(2021, 7, 5))
    registry = TestPartnerRegistry.from_directories([Mocks.LIBRARY])
    space = ParameterSpace(assembly.model)

    def run_point(index: int, values: Mapping[str, Any], label: str) -> IsolationRun:
        """One sweep point's run."""
        return run_isolation(assembly, values, registry, AssemblyResolver([Mocks.LIBRARY]), tmp_path / f"p{index}", label)

    changed: Dict[str, Any] = {"parameter": "set_temperature_in_celsius", "direction": MonotoneDirection.INCREASING}
    declaration = heater(MonotoneDirection.INCREASING).model_copy(update=changed)
    without_thermostat = [base for base in deterministic_samples(space) if not base.values["with_thermostat"]]
    with pytest.raises(AssemblyCheckFailure, match=r"set_temperature_in_celsius rises: .* on 2021-07-05 from every base"):
        checks.evaluate_declaration(run_point, space, without_thermostat, declaration)
    assert not list(tmp_path.glob("*"))
