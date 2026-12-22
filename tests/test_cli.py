"""Tests for the ``hisim`` command line: the verbs, their output and their exit codes.

Every test drives the real command the way a user does — a list of words handed to
:func:`hisim.cli.main` — and reads what it wrote. Nothing is mocked and no subprocess is started:
the command returns its exit code rather than exiting, so the whole surface a user meets, from
argument parsing to the message on the error stream, is exercised in process.

What is asserted is what a user relies on. ``describe`` has to name the presets, the constructors
and the sizable fields of a class, because a wrong or missing one sends an author to write a file
the executor will reject. ``facts`` has to state where each sized value came from, and to refuse a
file the executor refuses, with the same message. ``schema`` has to produce exactly the committed
file. And ``run`` has to leave a result directory holding the three artifacts every run writes.
"""

import json
import os
import re
from pathlib import Path
from typing import Any, ClassVar

import pytest

from hisim import cli
from hisim.cli import ExitCodes, main
from hisim.energy_system.audit import AuditWriter
from hisim.energy_system.comments import AnnotatedEmitter
from hisim.energy_system.schema_export import default_schema_path
from hisim.lpg.store import LpgProfileStore
from hisim.preparation.manifest import PreparationManifest
from tests.functions_for_testing import LocalLpgStandIn


class Fixtures:
    """The files the command-line tests run against, and where they live.

    The minimal mockup is the one energy system every class of which is converted, so it is what
    ``facts`` and ``run`` are exercised on; the heat-pump mockup is the file that is still
    expected to be refused, which is what makes the refusal path testable.
    """

    #: Directory holding the normative mockups, which are the format's design reference.
    MOCKUPS: ClassVar[Path] = Path(__file__).resolve().parents[1] / "roadmap" / "declarative_energy_systems"

    #: The gas-boiler household: the file that loads, resolves, builds and runs today.
    MINIMAL: ClassVar[Path] = MOCKUPS / "energy_system_mockup_minimal.yaml"

    #: The heat-pump household, whose classes P4 has still to convert.
    HEAT_PUMP: ClassVar[Path] = MOCKUPS / "energy_system_mockup.yaml"

    #: One January day at a quarter-hour resolution: long enough to run every state machine,
    #: short enough for a test suite.
    PARAMETERS: ClassVar[Path] = (
        Path(__file__).resolve().parents[1] / "simulation_parameters" / "one_day_15min_export.simulation.yaml"
    )

    #: The configuration class ``describe`` is exercised on: the one with the most presets, a
    #: sized power band and contributed facts, so a single output covers every section.
    BOILER_CONFIG: ClassVar[str] = "hisim.components.generic_boiler.GenericBoilerConfig"

    #: The component class whose configuration is the same one, reached the other way round.
    BOILER_COMPONENT: ClassVar[str] = "hisim.components.generic_boiler.GenericBoiler"

    #: The configuration class whose three presets differ in nothing but plain fields, which is
    #: what the ``sets`` line exists for: without it all three describe identically (F-21).
    HEAT_SOURCE_CONFIG: ClassVar[str] = "hisim.components.simple_heat_source.SimpleHeatSourceConfig"

    #: The configuration class whose canonical preset accepts every field default, which is what
    #: a preset with no ``sets`` line at all looks like.
    BOILER_CONTROLLER_CONFIG: ClassVar[str] = (
        "hisim.components.generic_boiler.GenericBoilerControllerConfig"
    )

    #: The heat-distribution controller, whose emitter-rating law is a lambda over three sibling fields (F-22).
    EMITTER_CONTROLLER_CONFIG: ClassVar[str] = (
        "hisim.components.heat_distribution_system.HeatDistributionControllerConfig"
    )

    #: The heating curve, whose heating limit is a plain sourced default rather than a sizing law.
    HEATING_CURVE_CONFIG: ClassVar[str] = "hisim.components.heating_curve.HeatingCurveControllerConfig"

    #: The household, the one class with preparation steps.
    HOUSEHOLD_CONFIG: ClassVar[str] = "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig"

    #: A recorded file whose one occupancy computes its household with the local LoadProfileGenerator.
    COMPUTED_HOUSEHOLD: ClassVar[Path] = (
        Path(__file__).resolve().parents[1] / "energy_systems" / "household_oil_building_sizer.energy_system.yaml"
    )


@pytest.mark.base
def test_describe_prints_the_presets_sizable_fields_and_facts_of_a_class(capsys) -> None:
    """Catches a description that omits what an author needs to write an entry.

    The three sections are what a file's ``preset``, ``config`` and ``sizing_sources`` keys are
    written from, so a missing one makes the command useless for the job it exists for.
    """
    code = main(["energy-system", "describe", Fixtures.BOILER_CONFIG])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    assert "GenericBoilerConfig" in printed
    assert "condensing_gas" in printed and "condensing_gas_12kw" in printed
    assert "maximal_thermal_power_in_watt" in printed
    assert "heating_load_in_watt (ONE)" in printed
    assert "facts provided" in printed


@pytest.mark.base
def test_describe_shows_a_preset_the_law_that_preset_assigns(capsys) -> None:
    """A preset that computes a field its own way says so beside that preset (F-18).

    The pellet and wood-chip boilers derive their minimum power from their maximum, where the
    field itself declares a constant zero. Before this line existed, the presets section filed
    the field under ``AUTO`` and said nothing else, so an author reading the description was
    told the pellet boiler used the condensing gas boiler's arithmetic.
    """
    code = main(["energy-system", "describe", Fixtures.BOILER_CONFIG])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    presets = printed.split("presets", 1)[1].split("constructors", 1)[0]
    pellets = presets.split("pellets", 1)[1].split("wood_chips", 1)[0]
    assert 'law: minimal_thermal_power_in_watt = 0.08333333333333333 * Self("maximal_thermal_power_in_watt")' in pellets
    # the preset that assigns no law of its own keeps its two lines and gains no third
    condensing = presets.split("condensing_gas", 1)[1].split("condensing_gas_12kw", 1)[0]
    assert "law:" not in condensing
    # and the field's own declared law is still what the sizable fields section prints
    assert 'law: 0.2 * Self("maximal_thermal_power_in_watt")' in printed.split("sizable fields", 1)[1]


@pytest.mark.base
@pytest.mark.parametrize(
    "class_path, fact",
    [
        ("hisim.components.building.BuildingConfig", "roof_area_in_m2"),
        ("hisim.components.generic_pv_system.PVSystemConfig", "pv_peak_power_in_watt"),
        ("hisim.components.generic_boiler.GenericBoilerConfig", "energy_carrier"),
        ("hisim.components.generic_boiler.GenericBoilerConfig", "heating_value_of_fuel_in_kwh_per_liter"),
        ("hisim.components.generic_boiler.GenericBoilerConfig", "fuel_density_in_kg_per_m3"),
    ],
)
def test_describe_lists_each_batch_one_fact_under_its_provider(capsys, class_path: str, fact: str) -> None:
    """Every fact R2.1 added is visible as provided by the class that computes it.

    ``describe`` is where an author finds out which component can supply the fact a
    ``sizing_sources`` line has to name, so a contributed fact that does not reach this output is
    a fact nobody can be pointed at.
    """
    code = main(["energy-system", "describe", class_path])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    provided = printed.split("facts provided", 1)[1]
    assert fact in provided


@pytest.mark.base
def test_describe_prints_the_values_a_preset_sets_on_the_plain_fields(capsys) -> None:
    """A preset states the plain fields it moves off their class default (F-21).

    Failure mode caught: two presets of one class describing identically because everything
    that distinguishes them is a plain field. The three heat sources are the sharpest case —
    each is a kind of source plus at most one number, and the sizing touches none of it — so
    before this line an author reading the description could not tell them apart at all.
    """
    code = main(["energy-system", "describe", Fixtures.HEAT_SOURCE_CONFIG])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    presets = printed.split("presets", 1)[1].split("constructors", 1)[0]
    assert (
        "      sets: heat_source_type = CONSTANT_THERMAL_POWER,\n"
        "            power_th_in_watt = 5000.0\n"
    ) in presets
    assert (
        "      sets: heat_source_type = CONSTANT_TEMPERATURE,\n"
        "            temperature_output_in_celsius = 5\n"
    ) in presets
    # a preset that changes one field states it on the label's own line and needs no second
    assert "      sets: heat_source_type = NEAR_SURFACE_BRINE_TEMPERATURE\n" in presets


@pytest.mark.base
def test_describe_prints_no_sets_line_for_a_preset_that_changes_nothing(capsys) -> None:
    """A preset that accepts every plain default has no ``sets`` line at all (F-21).

    Failure mode caught: a ``sets:`` label followed by a parenthesised "nothing", which is what
    the two sizable lines already say for their own half and which would put a line nobody reads
    under most presets of most classes. The modulating boiler controller is such a preset: it is
    the class defaults under a name.
    """
    code = main(["energy-system", "describe", Fixtures.BOILER_CONTROLLER_CONFIG])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    presets = printed.split("presets", 1)[1].split("constructors", 1)[0]
    modulating = presets.split("modulating", 1)[1].split("on_off", 1)[0]
    assert "sets:" not in modulating
    # while the preset next to it, which does change three plain fields, states all three
    on_off = presets.split("on_off", 1)[1]
    assert "sets: is_modulating = False," in on_off
    assert "minimum_resting_time_in_seconds = 0" in on_off


@pytest.mark.base
def test_describe_prints_what_a_lambda_law_computes_rather_than_its_class(capsys) -> None:
    """A law written as a lambda describes its arithmetic, not ``<Class>.<lambda>`` (F-22).

    Failure mode caught: the emitter-rating law, a lambda over three sibling fields, describing that field as
    ``law: HeatDistributionControllerConfig.<lambda>``, which reads as a description gone wrong.
    """
    code = main(["energy-system", "describe", Fixtures.EMITTER_CONTROLLER_CONFIG])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    sizable = printed.split("sizable fields", 1)[1]
    assert 'law: 1.1 * Self("heating_load_of_building_in_watt")' in sizable
    assert "<lambda>" not in printed


@pytest.mark.base
def test_describe_prints_the_heating_limit_as_a_plain_default(capsys) -> None:
    """Catches the heating limit becoming sizable again, or losing its sourced 15 °C default."""
    code = main(["energy-system", "describe", Fixtures.HEATING_CURVE_CONFIG])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    plain, sizable = printed.split("sizable fields", 1)
    assert "set_heating_threshold_outside_temperature_in_celsius" in plain
    assert "15.0" in plain
    assert "set_heating_threshold_outside_temperature_in_celsius" not in sizable


@pytest.mark.base
def test_describe_accepts_the_component_class_a_file_writes(capsys) -> None:
    """Catches the command demanding the configuration class an author never spells.

    A file names the component, so that is the name an author has in hand; being forced to know
    the configuration class as well would make the command answer a question nobody asked.
    """
    component = main(["energy-system", "describe", Fixtures.BOILER_COMPONENT])
    from_component = capsys.readouterr().out
    config = main(["energy-system", "describe", Fixtures.BOILER_CONFIG])
    from_config = capsys.readouterr().out

    assert component == config == ExitCodes.OK
    assert from_component == from_config


@pytest.mark.base
def test_describe_shows_a_named_constructor_with_its_parameters(capsys) -> None:
    """Catches the constructor form being invisible from the command line (AC-P2.15)."""
    code = main(["energy-system", "describe", "hisim.components.weather.Weather"])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    assert "for_location(location:" in printed


@pytest.mark.base
def test_describing_something_that_is_not_a_config_class_is_a_usage_error(capsys) -> None:
    """Catches a mistyped class path being reported as a file problem or as a traceback."""
    code = main(["energy-system", "describe", "hisim.components.nowhere.Nothing"])
    captured = capsys.readouterr()

    assert code == ExitCodes.USAGE
    assert "cannot be imported" in captured.err


@pytest.mark.base
def test_facts_prints_where_every_sized_value_of_a_file_comes_from(capsys) -> None:
    """Catches the resolution table losing a provider, a consumer or the rule that bound them.

    This is the report an author reads instead of guessing, and it has to hold all three halves:
    who provides a fact, who reads one, and which provider each read actually resolved to.
    """
    code = main(["energy-system", "facts", str(Fixtures.MINIMAL)])
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    assert "facts provided" in printed and "facts consumed" in printed
    assert "heating_load_in_watt" in printed
    assert "boiler.heating_load_in_watt" in printed
    assert "<- building" in printed
    assert "[UNIQUE]" in printed


@pytest.mark.base
def test_facts_refuses_a_file_the_executor_refuses_and_says_why(capsys) -> None:
    """Catches the command being more permissive than a run, which would be worse than useless.

    The mockup is refused for whichever of its known gaps the executor meets first (see
    ``ExpectedFailures`` in ``test_energy_system_classes``); which one that is moves as the
    component sweep converts classes, so the assertion is on a refusal code being reported, not
    on a particular one.
    """
    code = main(["energy-system", "facts", str(Fixtures.HEAT_PUMP)])
    captured = capsys.readouterr()

    assert code == ExitCodes.FILE_REJECTED
    assert re.search(r"\bEF-\d+\b", captured.err), captured.err


@pytest.mark.base
def test_schema_writes_exactly_the_committed_file(tmp_path: Path, capsys) -> None:
    """Catches the export and the committed schema drifting apart in either direction."""
    target = tmp_path / "exported.schema.json"

    code = main(["energy-system", "schema", "--out", str(target)])
    capsys.readouterr()

    assert code == ExitCodes.OK
    assert target.read_text(encoding="utf-8") == default_schema_path().read_text(encoding="utf-8")


@pytest.mark.base
def test_run_simulates_a_file_and_leaves_the_three_artifacts_behind(tmp_path: Path, capsys) -> None:
    """Catches a run that finishes without writing down what it ran.

    A record that states every decided value, its audit companion and the flat log of every wire
    are what makes a finished run reproducible and reviewable, so the command is only correct if
    all three are there afterwards.
    """
    results = tmp_path / "results"

    code = main(
        [
            "energy-system",
            "run",
            str(Fixtures.MINIMAL),
            str(Fixtures.PARAMETERS),
            "--result-dir",
            str(results),
        ]
    )
    printed = capsys.readouterr().out

    assert code == ExitCodes.OK
    assert str(results) in printed
    assert (results / AnnotatedEmitter.RECORD_FILENAME).is_file()
    assert (results / AuditWriter.AUDIT_FILENAME).is_file()
    assert (results / AuditWriter.CONNECTIONS_FILENAME).is_file()


@pytest.mark.base
def test_describe_lists_the_preparation_steps_and_what_each_files_in_the_cache(capsys) -> None:
    """Catches a class's preparation work hidden from its description, or a class without any given some."""
    assert main(["energy-system", "describe", Fixtures.HOUSEHOLD_CONFIG]) == ExitCodes.OK
    steps = capsys.readouterr().out.split("preparation steps", 1)[1]
    assert "LPG_HOUSEHOLD_RESULT" in steps and "cached: the results of LpgCalcSpec" in steps
    assert "reads: LPG_HOUSEHOLD_RESULT" in steps and "cached: nothing; held in memory" in steps

    assert main(["energy-system", "describe", Fixtures.BOILER_CONFIG]) == ExitCodes.OK
    assert capsys.readouterr().out.split("preparation steps", 1)[1].split() == ["(none)"]


@pytest.mark.base
def test_prepare_warms_an_empty_cache_so_that_a_second_preparation_computes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    """Catches the command computing nothing, computing twice, or a manifest that does not name every cache file.

    Only the generator is replaced (``LocalLpgStandIn.install_generator``): the profile store files the profile in the
    cache as for real, and the write guard of the calculation refuses a write outside the cache and the run directory.
    """
    cache = tmp_path / "cache"
    monkeypatch.setenv("HISIM_CACHE_DIRECTORIES", str(cache))
    computed = LocalLpgStandIn.install_generator(monkeypatch, 4_658.0)
    out = tmp_path / "out"

    code = main(["energy-system", "prepare", str(Fixtures.COMPUTED_HOUSEHOLD), str(Fixtures.PARAMETERS), "--out", str(out)])

    assert code == ExitCodes.OK, capsys.readouterr().err
    assert "lpg_household_result: 1 cache entries" in capsys.readouterr().out
    assert len(computed) == 1
    lines = {line["kind"]: line["entries"] for line in json.loads((out / PreparationManifest.FILE_NAME).read_text(encoding="utf-8"))}
    assert sorted(lines) == ["building_solar_gains", "lpg_household_result", "pv_series", "weather_series"]
    for [entry] in lines.values():
        assert Path(entry["cache_file"]).is_file() and Path(entry["cache_file"]).parent == cache
    assert lines["lpg_household_result"][0]["key"] == LpgProfileStore.key_of(computed[0]).digest
    assert sorted(path.name for path in out.iterdir()) == [PreparationManifest.FILE_NAME]

    assert main(["energy-system", "prepare", str(Fixtures.COMPUTED_HOUSEHOLD), str(Fixtures.PARAMETERS)]) == ExitCodes.OK
    assert len(computed) == 1


@pytest.mark.base
def test_prepare_refuses_a_household_the_generator_cannot_compute(tmp_path: Path, monkeypatch, capsys) -> None:
    """Catches a failed preparation ending in the success code, or a refusal that does not say what failed."""
    monkeypatch.setenv("HISIM_CACHE_DIRECTORIES", str(tmp_path / "cache"))

    def generator_down(store: LpgProfileStore, calcspecs: Any, cache_directory: str) -> Any:
        raise RuntimeError("the generator is down")

    monkeypatch.setattr(LpgProfileStore, "computed_profiles_of", generator_down)

    code = main(["energy-system", "prepare", str(Fixtures.COMPUTED_HOUSEHOLD), str(Fixtures.PARAMETERS)])

    assert code == ExitCodes.FILE_REJECTED
    assert "EF-4L" in capsys.readouterr().err


@pytest.mark.base
def test_a_command_line_naming_no_verb_is_a_usage_error(capsys) -> None:
    """Catches a bare invocation running something instead of printing what there is to run."""
    assert main([]) == ExitCodes.USAGE
    assert main(["energy-system"]) == ExitCodes.USAGE
    capsys.readouterr()


#: A variable no real environment holds, so the test can tell a file that was read from one that
#: was not without touching the two variables a developer may legitimately have set.
DOTENV_SENTINEL = "HISIM_TEST_DOTENV_SENTINEL"


@pytest.mark.base
def test_the_command_line_reads_the_environment_file_on_start_up(tmp_path: Path, monkeypatch, capsys) -> None:
    """Catches the console script running without the credentials the module entry point has.

    ``hisim/hisim_main.py`` reads the ``.env`` that holds HiSim's environment variables, such as
    ``HISIM_CACHE_DIRECTORIES``, so a run started the other documented way has to read the same
    file or it runs with another configuration than the module entry point. python-dotenv resolves that file by
    walking up from the directory of the module that calls it, and from the working directory
    instead whenever a tracer is installed, so the sentinel is planted on both paths: what is
    asserted is that the file was read, not which of the two python-dotenv happened to take.
    """
    beside_the_package = Path(cli.__file__).parent / ".env"
    if beside_the_package.exists():  # a real one, which a test must never overwrite
        pytest.skip(f"{beside_the_package} exists")
    written = f"{DOTENV_SENTINEL}=read\n"
    beside_the_package.write_text(written, encoding="utf-8")
    (tmp_path / ".env").write_text(written, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(DOTENV_SENTINEL, raising=False)

    try:
        code = main(["energy-system", "schema", "--out", str(tmp_path / "exported.schema.json")])
        loaded = os.environ.get(DOTENV_SENTINEL)
    finally:
        beside_the_package.unlink()
        os.environ.pop(DOTENV_SENTINEL, None)
    capsys.readouterr()

    assert code == ExitCodes.OK
    assert loaded == "read"
