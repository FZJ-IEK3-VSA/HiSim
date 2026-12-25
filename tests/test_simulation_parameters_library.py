"""The shared simulation-parameters library: every file loads, is named for itself, and is unique.

Three faults are caught here: an option in a file that no longer exists, a file whose name does not say what is in it, and
two files that describe the same run. The JSON files in ``energy_systems/parameters/`` are held to the first and the last.

The library is small and read by hand, so the tests read it the same way: they load every file
that is in the directory rather than a list of names, and a new file is covered the moment it is
committed.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, List

import pytest

from hisim.energy_system.executor import SimulationParametersReader
from hisim.energy_system.parameters_format import (
    ParameterFileName,
    ParameterFileWriter,
    ParameterNormalisation,
)
from hisim.energy_system.errors import EnergySystemFormatError
from hisim.postprocessingoptions import PostProcessingOptions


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
        ("WRITE_COMPONENT_CONFIGS_TO_JSON", "Every run writes realized.energy_system.yaml; delete the option."),
        ("WRITE_CONFIGS_FOR_SCENARIO_EVALUATION_TO_JSON", "Every run writes realized.energy_system.yaml; delete the option."),
        ("WRITE_KPIS_TO_JSON_FOR_BUILDING_SIZER", "Delete the option, and use WRITE_KPIS_TO_JSON for the KPIs of the run."),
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
@pytest.mark.parametrize("paths", [Library.files(), Library.json_files()], ids=["yaml", "json"])
def test_no_two_library_files_describe_the_same_run(paths: List[Path]) -> None:
    """Catches a second file for a run its directory already has, for example the same options in another order."""
    seen: dict = {}
    for path in paths:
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
    assert "one_week_minutely_kpis_costs.simulation.yaml" in names
    assert "2021_15min_kpis_costs_scenarios.simulation.yaml" in names
    assert "2021_minutely_kpis_costs_export.simulation.yaml" in names
