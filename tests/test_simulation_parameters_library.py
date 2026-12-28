"""The shared simulation-parameters library: every file loads, is named for itself, and is unique.

Three faults of a file are caught here: an option that no longer exists, a name that does not say what is in the file, and
a second file for the same run. The rules behind the last two are tested on their own as well: what counts as the same run,
and how a name is made. The JSON files in
``energy_systems/parameters/`` are held to the first and the last.

The library is small and read by hand, so the tests read it the same way: they load every file
that is in the directory rather than a list of names, and a new file is covered the moment it is
committed.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import ClassVar, List, Tuple

import pytest

from hisim.energy_system.errors import EnergySystemFormatError
from hisim.energy_system.executor import SimulationParametersReader
from hisim.energy_system.parameters_format import ParameterFileName, ParameterFileWriter, ParameterNormalisation
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters


class Library:
    """Where the files are and how they are read, stated once for every test below."""

    #: The directory itself.
    DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent.parent / "simulation_parameters"

    #: The JSON files of the same kind, which are named by hand and so are held only to loading and to being unique.
    JSON_DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent.parent / "energy_systems" / "parameters"

    #: Every parameter file in it, in a stable order.
    @classmethod
    def files(cls) -> List[Path]:
        """Returns every committed parameter file of the library, sorted by name.

        Returns:
            The files; never empty, since an empty library would make every test below vacuous.
        """
        found = sorted(cls.DIRECTORY.glob(f"*{ParameterFileName.SUFFIX}"))
        assert found, f"no parameter files in {cls.DIRECTORY}"
        return found

    @classmethod
    def json_files(cls) -> List[Path]:
        """Returns every committed JSON parameter file, sorted by name.

        Returns:
            The files; never empty, for the same reason as :meth:`files`.
        """
        found = sorted(cls.JSON_DIRECTORY.glob("*.simulation.json"))
        assert found, f"no parameter files in {cls.JSON_DIRECTORY}"
        return found

    @classmethod
    def one_day(cls) -> SimulationParameters:
        """Returns the parameters of the one-day file, read anew, so that a test may change them."""
        return SimulationParametersReader.read(cls.DIRECTORY / "one_day_15min_export.simulation.yaml")


def library_files() -> List[Path]:
    """Collects the library's files for parametrisation.

    Returns:
        The files, so that each one is its own test case and a failure names it.
    """
    return Library.files()


@pytest.mark.base
@pytest.mark.parametrize("path", library_files() + Library.json_files(), ids=lambda path: path.name)
def test_a_library_file_loads_and_names_only_live_options(path: Path) -> None:
    """Catches a parameter file that cannot be used, or that names an option that no longer is.

    An option that has been retired leaves the name behind in every file that asked for it, and
    the Python reader resolves names with ``PostProcessingOptions[name]`` — a ``KeyError`` naming
    the string, raised wherever the file is loaded rather than where it is wrong.
    """
    parameters = SimulationParametersReader.read(path)

    assert parameters.end_date > parameters.start_date
    assert parameters.seconds_per_timestep > 0
    for option in parameters.post_processing_options:
        assert isinstance(PostProcessingOptions(option), PostProcessingOptions)


@pytest.mark.base
@pytest.mark.parametrize(
    "name, advice",
    [
        ("GENERATE_PDF_REPORT", "HiSim writes no PDF report any more. Delete the option"),
        ("INCLUDE_IMAGES_IN_PDF_REPORT", "HiSim writes no PDF report any more. Delete the option"),
        ("COMPUTE_OPEX", "Delete the option, and use COMPUTE_LIFECYCLE_COSTS for the costs of the run"),
        ("COMPUTE_CAPEX", "Delete the option, and use COMPUTE_LIFECYCLE_COSTS for the costs of the run"),
        ("INCLUDE_CONFIGS_IN_PDF_REPORT", "HiSim writes no PDF report any more. Delete the option"),
        ("WRITE_COMPONENTS_TO_REPORT", "HiSim writes no PDF report any more. Delete the option"),
        ("WRITE_ALL_OUTPUTS_TO_REPORT", "HiSim writes no PDF report any more. Delete the option"),
        ("WRITE_NETWORK_CHARTS_TO_REPORT", "HiSim writes no PDF report any more. Delete the option"),
        ("WRITE_COMPONENT_CONFIGS_TO_JSON", "Every run writes realized.energy_system.yaml; delete the option."),
        ("WRITE_CONFIGS_FOR_SCENARIO_EVALUATION_TO_JSON", "Every run writes realized.energy_system.yaml; delete the option."),
        ("WRITE_KPIS_TO_JSON_FOR_BUILDING_SIZER", "Delete the option, and use COMPUTE_KPIS with WRITE_KPIS_TO_JSON for the KPIs of the run."),
        (
            "PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION",
            "Delete the option, and use COMPUTE_KPIS with WRITE_KPIS_TO_JSON, or EXPORT_TO_CSV, for the results of the run.",
        ),
    ],
)
def test_a_file_that_names_a_removed_option_is_told_what_became_of_it(name: str, advice: str, tmp_path: Path) -> None:
    """Catches a removed option whose error lists every option there is instead of the file, the option and what to do.

    The advice is written out here, so that an entry lost from the table or put beside the wrong option fails.
    """
    path = tmp_path / "mine.simulation.yaml"
    path.write_text(
        "start_date: '2021-01-01T00:00:00'\nend_date: '2021-01-02T00:00:00'\nseconds_per_timestep: 900\n"
        f"post_processing_options: [COMPUTE_KPIS, {name}]\n",
        encoding="utf-8",
    )
    with pytest.raises(EnergySystemFormatError) as refused:
        SimulationParametersReader.read(path)

    message = str(refused.value)
    assert "mine.simulation.yaml" in message
    assert f"the post-processing option '{name}' was removed: " in message
    assert advice in message
    assert name not in PostProcessingOptions.__members__


@pytest.mark.base
@pytest.mark.parametrize("path", library_files(), ids=lambda path: path.name)
def test_a_library_file_is_named_for_what_is_in_it(path: Path) -> None:
    """Catches a file whose name does not say what is in it, which invites a second file with the same content."""
    normalised = ParameterNormalisation.normalise(SimulationParametersReader.read(path))

    assert path.name == f"{ParameterFileName.stem(normalised)}{ParameterFileName.SUFFIX}"


@pytest.mark.base
@pytest.mark.parametrize("path", library_files(), ids=lambda path: path.name)
def test_a_library_file_is_exactly_what_the_writer_would_write(path: Path) -> None:
    """Catches a file edited into a shape the writer does not produce.

    Examples: an unquoted country, an unsorted option list, a key the reader ignores.
    """
    normalised = ParameterNormalisation.normalise(SimulationParametersReader.read(path))

    assert path.read_text(encoding="utf-8") == ParameterFileWriter.text(normalised)


@pytest.mark.base
def test_no_two_library_files_describe_the_same_run() -> None:
    """Catches a second file for a run, in YAML or JSON, for example the same options in another order."""
    seen: dict = {}
    for path in [*Library.files(), *Library.json_files()]:
        normalised = ParameterNormalisation.normalise(SimulationParametersReader.read(path))
        key = repr(sorted(normalised.items(), key=lambda item: item[0]))
        assert key not in seen, f"{path.name} and {seen[key]} describe the same run"
        seen[key] = path.name


@pytest.mark.base
def test_the_library_covers_the_run_shapes_the_repository_talks_about() -> None:
    """Catches the library losing one of the shapes its README and its consumers name.

    Not every file is load-bearing, but four are: the one-day export pair
    of the guides, the golden gate's week, the building sizer's year and the full-year production run. A
    library that lost one of them would send a reader back to writing a file by hand, which is
    what it exists to prevent.
    """
    names = {path.name for path in Library.files()}

    assert "one_day_15min_export.simulation.yaml" in names
    assert "one_week_minutely_kpis.simulation.yaml" in names
    assert "2021_15min_kpis.simulation.yaml" in names
    assert "2021_minutely_kpis_export.simulation.yaml" in names


@pytest.mark.base
def test_retired_post_processing_option_numbers_are_never_reused() -> None:
    """Catches a new option with the number of a removed one, which would give an old option set another meaning."""
    live_numbers = {int(option) for option in PostProcessingOptions}
    removed_numbers = {9, 10, 11, 12, 14, 15, 17, 18, 20, 21, 22, 25}
    assert live_numbers.isdisjoint(removed_numbers)


@pytest.mark.base
def test_the_number_of_a_removed_option_is_refused() -> None:
    """Catches a removed option given by its number, 20 for the scenario evaluation, being ignored without a word."""
    start, end = datetime.datetime(2021, 1, 1), datetime.datetime(2021, 1, 2)

    with pytest.raises(ValueError, match="20 is not a valid PostProcessingOptions"):
        SimulationParameters(start_date=start, end_date=end, seconds_per_timestep=900, post_processing_options=[20])
    accepted = SimulationParameters(start_date=start, end_date=end, seconds_per_timestep=900, post_processing_options=[19])
    assert accepted.post_processing_options == [PostProcessingOptions.COMPUTE_KPIS]


@pytest.mark.base
def test_normalisation_ignores_the_machine() -> None:
    """Catches a comparison that makes one run look different on two machines.

    The cache and result directories belong to the machine. If they took part, two files for the same run would count as
    different, and the parameters written beside a run's results would name directories of the machine it ran on.
    """
    here = Library.one_day()
    elsewhere = Library.one_day()
    elsewhere.cache_dir_path = "/another-machine/hisim_inputs_cache/"
    elsewhere.cache_directories = ["/another-machine/shared_cache/"]
    elsewhere.result_directory = "/somewhere/else"

    assert ParameterNormalisation.normalise(here) == ParameterNormalisation.normalise(elsewhere)


@pytest.mark.base
def test_options_compare_as_a_sorted_set() -> None:
    """Catches a comparison that calls two runs different because of the order of their options.

    Two files that enable the same options in another order, or one of them twice, ask for the same post-processing.
    """
    one = Library.one_day()
    one.post_processing_options = [
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.EXPORT_TO_CSV,
    ]
    other = Library.one_day()
    other.post_processing_options = [
        PostProcessingOptions.EXPORT_TO_CSV,
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.EXPORT_TO_CSV,
    ]

    assert ParameterNormalisation.normalise(one) == ParameterNormalisation.normalise(other)


@pytest.mark.base
@pytest.mark.parametrize(
    "start, end, seconds, options, expected",
    [
        ("2021-01-01T00:00:00", "2021-01-02T00:00:00", 900, ("EXPORT_TO_CSV",), "one_day_15min_export"),
        ("2021-01-01T00:00:00", "2022-01-01T00:00:00", 60, ("PLOT_LINE",), "2021_minutely_plots"),
        ("2021-01-01T00:00:00", "2022-01-01T00:00:00", 60, ("PLOT_SYSTEM_OVERVIEW",), "2021_minutely_plots"),
        ("2021-01-01T00:00:00", "2021-01-08T00:00:00", 3600, (), "one_week_hourly_plain"),
        (
            "2021-03-01T00:00:00",
            "2021-03-04T12:00:00",
            120,
            ("COMPUTE_LIFECYCLE_COSTS",),
            "20210301T0000to20210304T1200_120s_lifecycle",
        ),
    ],
)
def test_a_name_describes_horizon_resolution_and_purpose(
    start: str, end: str, seconds: int, options: Tuple[str, ...], expected: str
) -> None:
    """Catches a name that does not follow from the content of the file alone.

    The last case is a period no word of the vocabulary covers, three and a half days: its name states both dates.
    """
    normalised = {
        "start_date": start,
        "end_date": end,
        "seconds_per_timestep": seconds,
        ParameterNormalisation.OPTIONS_KEY: options,
    }

    assert ParameterFileName.stem(normalised) == expected
