"""The day and the extra partners an assembly's test names, and a ``monotone`` entry whose KPI never moves."""

from __future__ import annotations

import dataclasses
import datetime
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Mapping, Tuple

import jsonschema
import pytest
import yaml
from pydantic import ValidationError

from hisim import cli
from hisim.config import ConfigurationRefusedError
from hisim.energy_system.assemblies.model import MonotoneDeclaration, MonotoneDirection, TestContract
from hisim.energy_system.assemblies.reader import AssemblyReader
from hisim.energy_system.assemblies.resolver import AssemblyResolver, ResolvedAssembly
from hisim.energy_system.assemblies.schema import AssemblySchemaBuilder
from hisim.energy_system.document import RawDocument
from hisim.energy_system.errors import EnergySystemFormatError
from tests.assemblies import checks, library_contracts
from tests.assemblies.checks import AssemblyCheckFailure, SweptSeries
from tests.assemblies.helpers import Mocks, Real
from tests.assemblies.isolation import SUBJECT, IsolationRun, isolation_document, one_day, run_isolation
from tests.assemblies.partners import TestPartnerMissingError, TestPartnerRegistry
from tests.assemblies.samples import MONOTONE_STEPS, ParameterSpace, deterministic_samples

pytestmark = pytest.mark.assemblies


class Minimal:
    """A minimal assembly whose ``tests:`` block starts with the given text, read by HiSim and checked as an editor does."""

    #: Days a test may name, as the file writes them.
    DAYS: ClassVar[Tuple[str, ...]] = ("2021-01-01", "2021-02-28", "2021-07-05", "2021-12-31")

    #: What is no day of 2021 in the one form: another form, a day the calendar lacks, another year, no day at all.
    NO_DAYS: ClassVar[Tuple[str, ...]] = (
        "5 July", "2021-7-5", "20210705", "2021-W27-1", "2021-07-05T12:00:00", "2021-02-29", "2021-02-30", "2021-04-31", "2021-13-01",
        "2020-12-31", "2022-01-01", "2024-03-15", "9999-12-31", "2021", "null", "true", "[2021-07-05]",
    )

    PARTNERS: ClassVar[Tuple[str, ...]] = ("[]", "[PVArray]", "[PVArray, HeatPump]")

    #: No list, a name twice, and entries that are no name.
    NO_PARTNERS: ClassVar[Tuple[str, ...]] = (
        "PVArray", "null", "3", "true", "{PVArray: HeatPump}", "[PVArray, HeatPump, PVArray]", "[PV Array]", "[PV-Array]", '[""]', "[3]", "[null]",
    )

    @staticmethod
    def text(block: str) -> str:
        """The text of the file."""
        return (
            "schema_version: 6\nkind: assembly\nname: test/minimal\ndescription: A sensor.\n"
            f"components:\n  Device: {{class: {Mocks.CLASSES}.MockWeather, preset: standard}}\n"
            f"tests: {{{block}bounds: [], monotone: []}}\n"
        )

    @classmethod
    def contract(cls, block: str) -> TestContract:
        """The test contract HiSim reads from the file."""
        model, _lines = AssemblyReader.read_text(cls.text(block), "test/minimal.assembly.yaml")
        assert model.tests is not None
        return model.tests

    @classmethod
    def validate(cls, block: str) -> None:
        """Check the file against the published schema."""
        jsonschema.validate(RawDocument.parse_text(cls.text(block), "minimal"), AssemblySchemaBuilder().build())


def with_tests(path: str, library: Path, **changes: Any) -> ResolvedAssembly:
    """An assembly of a library with some fields of its test contract replaced."""
    assembly = AssemblyResolver([library]).resolve(path, "test")
    assert assembly.model.tests is not None
    tests = TestContract.model_validate({**dict(assembly.model.tests), **changes})
    return dataclasses.replace(assembly, model=assembly.model.model_copy(update={"tests": tests}))


def heater(direction: MonotoneDirection) -> MonotoneDeclaration:
    """The entry the sweeps below evaluate: the heat of the mock heater over its power."""
    return MonotoneDeclaration(parameter="power_in_watt", kpi="Heater energy", member="Heater", direction=direction)


@pytest.mark.parametrize("quoted", [False, True])
@pytest.mark.parametrize("day", Minimal.DAYS)
def test_a_day_of_2021_reads_with_and_without_quotation_marks(day: str, quoted: bool) -> None:
    """Catches the reader and the schema of an editor disagreeing on a day the run can simulate."""
    block = f'day: "{day}", ' if quoted else f"day: {day}, "
    assert Minimal.contract(block).day == datetime.date.fromisoformat(day)
    Minimal.validate(block)


@pytest.mark.parametrize("quoted", [False, True])
@pytest.mark.parametrize("day", Minimal.NO_DAYS)
def test_anything_else_is_refused_as_a_day_by_the_reader_and_the_schema(day: str, quoted: bool) -> None:
    """Catches a mistyped day running on another day, or failing far from the line that holds it."""
    block = f'day: "{day}", ' if quoted else f"day: {day}, "
    with pytest.raises(EnergySystemFormatError, match=r"tests\.day: expected a day of 2021 written as YYYY-MM-DD"):
        Minimal.contract(block)
    with pytest.raises(jsonschema.ValidationError):
        Minimal.validate(block)


def test_the_pattern_of_a_day_matches_the_calendar_of_2021() -> None:
    """Catches a month of the wrong length: the pattern matches 365 texts of the form 2021-MM-DD, the days of the year."""
    texts = [f"2021-{month:02d}-{day:02d}" for month in range(14) for day in range(33)]
    first = datetime.date(2021, 1, 1)
    days = [(first + datetime.timedelta(days=number)).isoformat() for number in range(365)]
    assert [text for text in texts if TestContract.DAY_PATTERN.fullmatch(text)] == days


@pytest.mark.parametrize("partners", Minimal.PARTNERS)
def test_a_list_of_distinct_names_is_read_as_partners(partners: str) -> None:
    """Catches the names or their order being lost, or an editor refusing them."""
    assert list(Minimal.contract(f"partners: {partners}, ").partners) == yaml.safe_load(partners)
    Minimal.validate(f"partners: {partners}, ")


@pytest.mark.parametrize("partners", Minimal.NO_PARTNERS)
def test_anything_else_is_refused_as_partners_by_the_reader_and_the_schema(partners: str) -> None:
    """Catches a text being read as a list of letters, and an empty key as a test without partners."""
    with pytest.raises(EnergySystemFormatError, match=r"tests\.partners: expected a list of the names of test partners, each once"):
        Minimal.contract(f"partners: {partners}, ")
    with pytest.raises(jsonschema.ValidationError):
        Minimal.validate(f"partners: {partners}, ")


def test_a_test_contract_built_in_python_obeys_the_rules_of_the_file() -> None:
    """Catches the rules standing in the reader only: a time of day would be cut off, and a name would count twice."""
    with pytest.raises(ValidationError, match="a day of 2021"):
        TestContract(day=datetime.datetime(2021, 7, 5, 12))
    with pytest.raises(ValidationError, match="each once"):
        TestContract(partners=("PVArray", "PVArray"))


def test_a_test_block_without_a_day_runs_on_the_first_of_january_beside_no_extra_partner() -> None:
    """The defaults of the two fields."""
    assert Minimal.contract("").day == datetime.date(2021, 1, 1) and Minimal.contract("").partners == ()


def test_describe_shows_the_day_and_the_partners(capsys: pytest.CaptureFixture) -> None:
    """Catches ``describe`` hiding under which conditions the contract holds."""
    assert cli.main(["energy-system", "describe", "control/ems_self_consumption"]) == 0
    (line,) = [line for line in capsys.readouterr().out.splitlines() if "2021-03-15" in line]
    assert all(name in line for name in ("PVArray", "HeatPump", "DHWStorage"))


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
    ("values", "flat"),
    [
        ((0.0, 0.0, 0.0), True), ((0.0, 1e-12, 0.0), True), ((0.0, 8e-10, 1.6e-9, 2.4e-9), True),
        ((5.0,), True), ((0.0, 0.0, 0.1), False),
    ],
)
def test_a_series_is_flat_when_it_would_pass_in_either_direction(values: Tuple[float, ...], flat: bool) -> None:
    """Catches the noise of a sum over a day counting as movement, one moving point being overlooked, or two tolerances."""
    assert SweptSeries(tuple(enumerate(values))).is_flat is flat
    if flat:
        assert all(checks.offending_pair(values, direction) is None for direction in MonotoneDirection)


def test_the_values_of_a_flat_series_name_the_points_a_member_refused() -> None:
    """Catches a message that calls a sweep flat without saying that a part of it did not run."""
    assert "6000" in str(SweptSeries(((500.0, 0.0), (1000.0, 0.0)), dropped=(6000.0,)))


class Sweeps:
    """Evaluates a ``monotone`` entry of ``mock/variant_heater`` on KPI values a test writes down, without a simulation."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, directory: Path, kpi_of: Callable[[int, int], float]) -> None:
        """Replace the KPI of a run by ``kpi_of(number of the sweep, number of the point)``."""
        self.assembly = with_tests("mock/variant_heater", Mocks.LIBRARY, day=datetime.date(2021, 7, 5))
        self.space = ParameterSpace(self.assembly.model)
        self.bases = [base for base in deterministic_samples(self.space) if base.values["power_in_watt"] == 2000.0][:3]
        self.directory = directory
        self.labels: List[str] = []
        monkeypatch.setattr(checks, "kpi_value", lambda run, *_: kpi_of(*divmod(self.labels.index(run.label), MONOTONE_STEPS)))

    def run_point(self, index: int, values: Mapping[str, Any], label: str) -> IsolationRun:
        """A run without results, which only carries its label."""
        del index, values
        self.labels.append(label)
        return IsolationRun(label, "mock/variant_heater", self.directory / "none")

    def refused_from(self, *numbers: int) -> Callable[[int, Mapping[str, Any], str], IsolationRun]:
        """A :meth:`run_point` whose component refuses its configuration at every point of the sweeps with these numbers."""

        def run_point(index: int, values: Mapping[str, Any], label: str) -> IsolationRun:
            """One run, refused or not."""
            run = self.run_point(index, values, label)
            refused = (len(self.labels) - 1) // MONOTONE_STEPS in numbers
            return dataclasses.replace(run, error=ConfigurationRefusedError("too large")) if refused else run

        return run_point

    def evaluate(self, direction: MonotoneDirection, refused: Tuple[int, ...] = ()) -> int:
        """Evaluate the entry from the three bases, some of them refused, and return how many sweeps that took."""
        checks.evaluate_declaration(self.refused_from(*refused), self.space, self.bases, heater(direction))
        return len(self.labels) // MONOTONE_STEPS


@pytest.mark.parametrize("direction", [MonotoneDirection.INCREASING, MonotoneDirection.DECREASING])
def test_an_entry_flat_from_every_base_fails_with_its_day_and_values(
    direction: MonotoneDirection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches an entry passing that would also pass with the sign of the physics reversed."""
    sweeps = Sweeps(monkeypatch, tmp_path, lambda number, point: float(number))
    with pytest.raises(AssemblyCheckFailure) as caught:
        sweeps.evaluate(direction)
    ids = [base.sample_id for base in sweeps.bases]
    assert len(set(ids)) == 3 and len(sweeps.labels) == 3 * MONOTONE_STEPS
    message = str(caught.value)
    assert message.startswith(
        f"mock/variant_heater monotone power_in_watt rises: Heater energy of Heater {direction.value}: no sweep on 2021-07-05 "
        f"tests the entry: the KPI is the same at every point from {ids[0]} (0 at 500, "
    )
    assert f"from {ids[1]} (1 at 500, " in message and f"from {ids[2]} (2 at 500, " in message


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


@pytest.mark.parametrize("direction", list(MonotoneDirection))
def test_an_entry_refused_from_every_base_fails(direction: MonotoneDirection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches a declaration nothing could be measured for passing or being skipped."""
    sweeps = Sweeps(monkeypatch, tmp_path, lambda number, point: 0.0)
    with pytest.raises(AssemblyCheckFailure, match="no sweep on 2021-07-05 tests the entry") as caught:
        sweeps.evaluate(direction, refused=(0, 1, 2))
    assert str(caught.value).count("a member refuses 4 of 4 points") == 3


def test_flat_and_refused_bases_together_fail_and_are_told_apart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches a refused base being called flat, or hiding that the others are flat."""
    sweeps = Sweeps(monkeypatch, tmp_path, lambda number, point: 0.0)
    with pytest.raises(AssemblyCheckFailure) as caught:
        sweeps.evaluate(MonotoneDirection.INCREASING, refused=(1,))
    message = str(caught.value)
    assert message.count("the KPI is the same at every point from") == 2 and message.count("a member refuses 4 of 4 points") == 1
    assert f"sweep of power_in_watt from {sweeps.bases[1].sample_id}: a member refuses" in message


@pytest.mark.parametrize("direction", [MonotoneDirection.INCREASING, MonotoneDirection.CONSTANT])
def test_a_refused_base_leaves_the_decision_to_the_next_one(
    direction: MonotoneDirection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a refusal ending the search although another base can test the entry."""
    rising = direction == MonotoneDirection.INCREASING
    assert Sweeps(monkeypatch, tmp_path, lambda number, point: float(point) if rising else 7.0).evaluate(direction, refused=(0,)) == 2


@pytest.mark.parametrize("direction", list(MonotoneDirection))
def test_an_entry_without_a_base_it_applies_to_fails(direction: MonotoneDirection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches an entry passing without a single run, with no base at all or with an ``applies_when`` none meets."""
    sweeps = Sweeps(monkeypatch, tmp_path, lambda number, point: float(point))
    with pytest.raises(AssemblyCheckFailure, match="it has no base to sweep from"):
        checks.evaluate_declaration(sweeps.run_point, sweeps.space, [], heater(direction))
    never = heater(direction).model_copy(update={"applies_when": {"power_in_watt": (1.0,)}})
    with pytest.raises(AssemblyCheckFailure, match="does not apply: power_in_watt is 2000.0"):
        checks.evaluate_declaration(sweeps.run_point, sweeps.space, sweeps.bases, never)
    assert not sweeps.labels


def test_the_pull_request_tier_sweeps_from_every_base_before_it_calls_an_entry_flat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Catches the rule not reaching the tests of the library: the other starting points missing, or a flat entry skipped."""
    library = library_contracts.ContractLibrary(Mocks.LIBRARY, size=1, seed=1, assembly_paths=["mock/variant_heater"])
    of_the_heater = [param for param in library.sweeps if param.values[0].declaration.parameter == "power_in_watt"]
    (sweep,) = [param.values[0] for param in of_the_heater if param.values[0].other_bases is not None]
    nightly = [param.values[0] for param in of_the_heater if param.values[0].other_bases is None]
    assert sweep.other_bases and set(map(id, sweep.other_bases)) == {id(other.base) for other in nightly if not other.base.nightly}

    labels: List[str] = []

    def run(*arguments: Any) -> IsolationRun:
        """A run without results, which only carries its label."""
        labels.append(arguments[-1])
        return IsolationRun(arguments[-1], "mock/variant_heater", tmp_path / "none")

    monkeypatch.setattr(library_contracts, "run_isolation", run)
    monkeypatch.setattr(checks, "kpi_value", lambda *_: 7.0)
    with pytest.raises(AssemblyCheckFailure, match="tests the entry"):
        library_contracts.test_monotone(sweep, tmp_path)
    assert len(labels) == MONOTONE_STEPS * (1 + len(sweep.other_bases))
    library_contracts.test_monotone(nightly[0], tmp_path)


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
    with pytest.raises(AssemblyCheckFailure, match=r"set_temperature_in_celsius rises: .* on 2021-07-05 tests the entry: the KPI is the same"):
        checks.evaluate_declaration(run_point, space, without_thermostat, declaration)
    assert not list(tmp_path.glob("*"))
