"""Result Path Provider Module.

Single source of truth for all result and artifact paths in the project.

A run is configured once via :meth:`ResultPathProviderSingleton.configure` (or the legacy
:meth:`ResultPathProviderSingleton.set_important_result_path_information`). The :class:`RunMode`
selects a sensible default directory layout, and individual artifacts (csv files, plots, KPIs,
reports, ...) are addressed through the typed :class:`ArtifactCategory` enum so callers no longer
hand-join path strings.

The thread-safe :class:`SingletonMeta` metaclass that makes the provider a singleton lives here
too, for want of another user: it came from ``hisim.sim_repository_singleton`` when that module
was deleted on 2026-09-12.
"""

import sys
import os
import re
import datetime
import enum
from pathlib import Path
from threading import Lock
from typing import Any, Dict, Optional, Union

from hisim.calculation_state import register_per_calculation_reset
from hisim.write_guard import CalculationDirectories


class RunMode(enum.Enum):

    """Determines the context a HiSim run is executed in.

    The run mode selects a sensible default directory layout (see ``DEFAULT_SORTING_OPTION_FOR_MODE``):
    - ``SINGLE``: a single interactive/CLI calculation -> ``FLAT``.
    - ``MASS``:   a parametric sweep / building sizer  -> hash enumeration.
    - ``TEST``:   unit and system-setup tests          -> ``FLAT``, no timestamp, test name in path.
    """

    SINGLE = 1
    MASS = 2
    TEST = 3


class SortingOptionEnum(enum.Enum):

    """A SortingOptionEnum class describing the directory naming/layout scheme."""

    DEEP = 1
    MASS_SIMULATION_WITH_INDEX_ENUMERATION = 2
    MASS_SIMULATION_WITH_HASH_ENUMERATION = 3
    FLAT = 4


# Default directory layout chosen per run mode. The run mode picks the layout; callers may still
# override it explicitly when configuring the provider.
DEFAULT_SORTING_OPTION_FOR_MODE: dict[RunMode, SortingOptionEnum] = {
    RunMode.SINGLE: SortingOptionEnum.FLAT,
    RunMode.MASS: SortingOptionEnum.MASS_SIMULATION_WITH_HASH_ENUMERATION,
    RunMode.TEST: SortingOptionEnum.FLAT,
}

# Descriptor arguments of configure() that MUST be provided for each run mode.
REQUIRED_CONFIGURE_ARGS_FOR_MODE: dict[RunMode, tuple[str, ...]] = {
    RunMode.SINGLE: ("model_name", "variant_name"),
    RunMode.MASS: ("model_name",),
    RunMode.TEST: ("test_name",),
}

# Descriptor arguments of configure() that MAY additionally be provided for each run mode.
# Anything provided that is neither required nor optional for the mode is rejected.
# (``base_path`` is intentionally not listed here: it is a root-location override allowed in any mode.)
OPTIONAL_CONFIGURE_ARGS_FOR_MODE: dict[RunMode, tuple[str, ...]] = {
    RunMode.SINGLE: (),
    RunMode.MASS: (
        "variant_name",
        "scenario_hash_string",
        "sorting_option",
        "further_result_folder_description",
    ),
    RunMode.TEST: (),
}


class ArtifactCategory(enum.Enum):

    """Typed sub-directories for the different kinds of artifacts a run produces."""

    CSV = "csv"
    PLOTS = "plots"
    KPIS = "kpis"
    REPORTS = "reports"
    LOGS = "logs"
    CACHE = "cache"


# https://refactoring.guru/design-patterns/singleton/python/example#example-1
class SingletonMeta(type):

    """A metaclass for a thread-safe implementation of Singleton.

    Its one user is :class:`ResultPathProviderSingleton` below, which is a legitimate
    singleton: a run has exactly one result directory, and every writer has to agree on
    it. The metaclass lived in ``hisim.sim_repository_singleton`` until that module -- the
    process-global component repository -- was retired on 2026-09-12, and it moved here
    with its last user rather than becoming a module of its own.
    """

    _instances: Dict[Any, Any] = {}

    _lock: Lock = Lock()
    # We now have a lock object that will be used to synchronize threads during first access to the Singleton.

    def __call__(cls, *args, **kwargs):
        """Possible changes to the value of the `__init__` argument do not affect the returned instance."""
        # Fast path, EAFP single lookup: once the singleton has been created the instance
        # already exists, so one ``cls._instances[cls]`` access returns it without taking
        # the lock. The earlier form probed the dict twice (``cls not in cls._instances``
        # then ``cls._instances[cls]``), recomputing ``hash(cls)`` and re-probing the slot
        # each time; ``try``/``except`` with no exception raised is near-zero cost in
        # CPython, so this halves the per-call dict work. The ``KeyError`` branch is taken
        # exactly once per class -- the same as plain double-checked locking -- because
        # ``super().__call__()`` always returns a real instance (never ``None``).
        try:
            return cls._instances[cls]
        except KeyError:
            # Now, imagine that the program has just been launched. Since there's no
            # Singleton instance yet, multiple threads can simultaneously reach this
            # point almost at the same time. The first of them will acquire the lock
            # and proceed further, while the rest will wait here.
            with cls._lock:
                # The first thread to acquire the lock, reaches this conditional,
                # goes inside and creates the Singleton instance. Once it leaves the
                # lock block, a thread that might have been waiting for the lock
                # release may then enter this section. But since the Singleton field
                # is already initialized, the thread won't create a new object.
                if cls not in cls._instances:
                    instance = super().__call__(*args, **kwargs)
                    cls._instances[cls] = instance
                return cls._instances[cls]


class ResultPathProviderSingleton(metaclass=SingletonMeta):

    """ResultPathProviderSingleton class.

    According to your storing options and your input information a result path is created.
    It is the single source of truth for the run's root directory as well as for all artifact
    sub-paths below it.
    """

    def __init__(
        self,
    ):
        """Initialize the class."""
        # Default base path is the package directory (e.g. hisim-privat), the parent of the hisim/ package.
        self.base_path: Optional[Path] = Path(__file__).resolve().parent.parent / "results"
        self.run_mode: RunMode = RunMode.SINGLE
        self.test_name: Optional[str] = None
        self.model_name: Optional[str] = None
        self.variant_name: Optional[str] = None
        self.scenario_hash_string: Optional[str] = None
        self.further_result_folder_description: Optional[str] = None
        self.sorting_option: SortingOptionEnum = SortingOptionEnum.FLAT
        self.time_resolution_in_seconds: Optional[int] = None
        self.simulation_duration_in_days: Optional[int] = None
        self.datetime_string: str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        #: True when the last configuration came from a ``Simulator`` deriving the path from its
        #: own setup module, rather than from a caller (a test, a harness, RenoVisor) that chose
        #: the path deliberately. Only the simulator reads it, to tell "somebody wants this exact
        #: directory" from "the previous in-process run left its directory behind".
        self.configured_by_simulator: bool = False
        #: The directory :meth:`claim_fresh_directory` or :meth:`adopt_directory` fixed for the
        #: running calculation. Once set, :meth:`get_result_directory_name` answers with it and
        #: nothing else, so every writer of the calculation agrees on one directory even where the
        #: layout would compute a different one on a second call (the index enumeration counts
        #: existing directories, and the calculation's own directory is one of them by then).
        self.claimed_directory: Optional[str] = None
        #: True when :attr:`claimed_directory` is a directory the caller named (:meth:`adopt_directory`)
        #: rather than one the calculation created for itself (:meth:`claim_fresh_directory`).
        self.directory_adopted: bool = False

    @classmethod
    def reset_if_stale(cls) -> None:
        """Drop what an earlier calculation left behind, keep what a caller configured for the next one.

        A configuration a previous simulator derived from its own setup module, or a directory a
        previous calculation claimed or adopted, belongs to that calculation and is dropped. A
        configuration a caller made deliberately and nothing has used yet -- a test choosing its
        directory, a building-sizer harness choosing a hash layout -- is kept for the calculation
        about to start. :class:`hisim.calculation_scope.CalculationScope` calls this as it opens.
        """
        provider = cls()
        if provider.configured_by_simulator or provider.claimed_directory is not None:
            cls.reset()

    @classmethod
    def reset(cls) -> None:
        """Drop the singleton instance so the next access starts fresh.

        Useful for unit tests to avoid global state leaking between test cases.
        """
        SingletonMeta._instances.pop(cls, None)  # pylint: disable=protected-access

    def configure(
        self,
        run_mode: RunMode,
        model_name: Optional[str] = None,
        variant_name: Optional[str] = None,
        scenario_hash_string: Optional[str] = None,
        sorting_option: Optional[SortingOptionEnum] = None,
        further_result_folder_description: Optional[str] = None,
        base_path: Optional[Union[str, Path]] = None,
        test_name: Optional[str] = None,
    ) -> None:
        """Configure the provider for a run.

        Each run mode only accepts the descriptor arguments that are meaningful for it; providing
        anything else (or omitting a required one) raises a ``ValueError``:

        - ``RunMode.SINGLE``: requires ``model_name`` and ``variant_name``; nothing else.
        - ``RunMode.MASS``:   requires ``model_name``; ``variant_name``, ``scenario_hash_string``,
          ``sorting_option`` and ``further_result_folder_description`` are optional (up to the user).
        - ``RunMode.TEST``:   requires ``test_name`` only.

        The ``run_mode`` picks the directory layout (overridable in ``MASS`` via ``sorting_option``).
        ``base_path`` is a root-location override allowed in any mode (e.g. for tests pointing at a
        temporary directory) and is not part of the per-mode descriptor validation.
        """
        self._validate_configure_arguments(
            run_mode=run_mode,
            provided_arguments={
                "model_name": model_name,
                "variant_name": variant_name,
                "scenario_hash_string": scenario_hash_string,
                "sorting_option": sorting_option,
                "further_result_folder_description": further_result_folder_description,
                "test_name": test_name,
            },
        )

        self.run_mode = run_mode
        if base_path is not None:
            self.base_path = Path(base_path)
        self.set_model_name(model_name=model_name)
        self.set_variant_name(variant_name=variant_name)
        self.set_scenario_hash_string(scenario_hash_string=scenario_hash_string)
        self.set_further_result_folder_description(
            further_result_folder_description=further_result_folder_description
        )
        if sorting_option is None:
            sorting_option = DEFAULT_SORTING_OPTION_FOR_MODE[run_mode]
        self.set_sorting_option(sorting_option=sorting_option)
        if run_mode == RunMode.TEST:
            self.test_name = sanitize_path_component(test_name)  # type: ignore[arg-type]
        # A deliberate configuration by a caller; the simulator must honour it as it stands.
        self.configured_by_simulator = False
        self.claimed_directory = None
        self.directory_adopted = False

    @staticmethod
    def _validate_configure_arguments(run_mode: RunMode, provided_arguments: dict[str, Optional[Union[str, SortingOptionEnum]]]) -> None:
        """Ensure that exactly the arguments meaningful for ``run_mode`` are provided."""
        if run_mode not in REQUIRED_CONFIGURE_ARGS_FOR_MODE:
            raise ValueError(f"Unknown run mode {run_mode!r}.")

        required = set(REQUIRED_CONFIGURE_ARGS_FOR_MODE[run_mode])
        allowed = required | set(OPTIONAL_CONFIGURE_ARGS_FOR_MODE[run_mode])
        provided = {name for name, value in provided_arguments.items() if value is not None}

        missing = required - provided
        if missing:
            raise ValueError(
                f"Run mode {run_mode.name} requires {sorted(required)} to be set, "
                f"but {sorted(missing)} {'is' if len(missing) == 1 else 'are'} missing."
            )

        not_allowed = provided - allowed
        if not_allowed:
            raise ValueError(
                f"Run mode {run_mode.name} does not accept {sorted(not_allowed)}; "
                f"allowed arguments are {sorted(allowed)} (plus base_path)."
            )

    def set_important_result_path_information(
        self,
        module_directory: str,
        model_name: str,
        variant_name: Optional[str],
        scenario_hash_string: Optional[str],
        sorting_option: SortingOptionEnum,
        further_result_folder_description: Optional[str] = None,
    ) -> None:
        """Set important result path information.

        Legacy entry point kept for backward compatibility. Prefer :meth:`configure`.
        """
        self.set_base_path(module_directory=module_directory)
        self.set_model_name(model_name=model_name)
        self.set_variant_name(variant_name=variant_name)
        self.set_sorting_option(sorting_option=sorting_option)
        self.set_scenario_hash_string(scenario_hash_string=scenario_hash_string)
        self.set_further_result_folder_description(further_result_folder_description=further_result_folder_description)
        self.configured_by_simulator = False
        self.claimed_directory = None
        self.directory_adopted = False

    def configure_for_simulator_run(self, module_directory: str, model_name: str) -> None:
        """Derive the path from the setup module the simulator is about to run, flat layout.

        The simulator's own fallback, used when nobody chose a result directory: the run lands in
        ``<module_directory>/results/<model_name>_<timestamp>``. It differs from
        :meth:`set_important_result_path_information` only in marking the configuration as
        simulator-derived, which is what lets a *second* in-process run recognize the first run's
        leftover path as stale instead of adopting it and overwriting that run's artifacts.

        Args:
            module_directory: Directory of the setup module; ``results`` is created underneath it.
            model_name: Name of the setup module, which names the run's directory.
        """
        self.set_important_result_path_information(
            module_directory=module_directory,
            model_name=model_name,
            variant_name=None,
            scenario_hash_string=None,
            sorting_option=SortingOptionEnum.FLAT,
        )
        self.configured_by_simulator = True

    def set_base_path(self, module_directory: Union[str, Path]) -> None:
        """Set base path."""
        self.base_path = Path(module_directory) / "results"

    def set_model_name(self, model_name: Optional[str]) -> None:
        """Set model name."""
        self.model_name = model_name

    def set_variant_name(self, variant_name: Optional[str]) -> None:
        """Set variant name."""
        if variant_name is None:
            variant_name = ""
        self.variant_name = variant_name

    def set_scenario_hash_string(self, scenario_hash_string: Optional[str]) -> None:
        """Set scenario hash string."""
        if scenario_hash_string is None:
            scenario_hash_string = ""

        self.scenario_hash_string = scenario_hash_string

    def set_further_result_folder_description(self, further_result_folder_description: Optional[str]) -> None:
        """Set further result folder description."""
        self.further_result_folder_description = further_result_folder_description

    def set_sorting_option(self, sorting_option: SortingOptionEnum) -> None:
        """Set sorting option."""
        self.sorting_option = sorting_option

    def set_time_resolution(self, time_resolution_in_seconds: int) -> None:
        """Set time resolution."""
        self.time_resolution_in_seconds = time_resolution_in_seconds

    def set_simulation_duration(self, simulation_duration_in_days: int) -> None:
        """Set simulation duration."""
        self.simulation_duration_in_days = simulation_duration_in_days

    def get_run_directory(self) -> Optional[str]:
        """Get the run's root directory (alias for :meth:`get_result_directory_name`)."""
        return self.get_result_directory_name()

    #: The layouts whose directory name carries a timestamp and nothing a caller chose to make it
    #: unique; :meth:`claim_fresh_directory` makes them unique by creating them exclusively.
    TIMESTAMPED_LAYOUTS: tuple = (SortingOptionEnum.FLAT, SortingOptionEnum.DEEP)

    def claim_fresh_directory(self, claimant: str = "the result path provider's caller") -> Optional[str]:
        """Create the configured directory and fix it for the running calculation.

        The flat and the deep layout name a directory by the model and a timestamp to the second,
        so two calculations of the same model started in the same second -- two runs in one reused
        process, two workers on one volume -- would share a directory and overwrite each other.
        Those are created exclusively, with a suffix on a collision; the layouts a caller names on
        purpose -- the test layout and the two mass-simulation enumerations, whose hash layout is
        deterministic so that ``skip_finished_results`` can find a finished run again -- are created
        if missing and otherwise used as they stand: their uniqueness is the caller's. The creation
        itself, and the registration with the running calculation that has to go with it, is
        :meth:`hisim.write_guard.CalculationDirectories.create_result_directory`; this method only
        supplies the name.

        Args:
            claimant: Who asks -- a simulator names itself -- so that a second simulator of one
                calculation is refused with both names.

        Returns:
            The claimed directory, created; ``None`` when the provider is not configured.

        Raises:
            hisim.write_guard.CalculationDirectoryError: When another claimant of the running
                calculation already has its result directory.
        """
        if self.claimed_directory is not None:
            if not self.directory_adopted:
                CalculationDirectories.confirm_claim(claimant)
            return self.claimed_directory
        directory = self.get_result_directory_name()
        if directory is None:
            return None
        unique = self.run_mode != RunMode.TEST and self.sorting_option in self.TIMESTAMPED_LAYOUTS
        claimed = CalculationDirectories.create_result_directory(directory, unique=unique, claimant=claimant)
        check_path_length(path=claimed)
        self.claimed_directory = claimed
        return claimed

    def adopt_directory(self, directory: Union[str, Path]) -> str:
        """Fix a directory the caller chose -- a RenoVisor job directory -- for the running calculation.

        It is registered with the running calculation as its result directory and created.

        Args:
            directory: The directory; created when missing.

        Returns:
            The directory as a string.
        """
        path = str(directory)
        CalculationDirectories.register_result_directory(path)
        os.makedirs(path, exist_ok=True)
        self.claimed_directory = path
        self.directory_adopted = True
        self.configured_by_simulator = False
        return path

    def get_result_directory_name(self) -> Optional[str]:
        """Get the result directory path."""

        if self.claimed_directory is not None:
            return self.claimed_directory

        if self.run_mode == RunMode.TEST:
            return self._get_test_directory_path()

        if (
            self.base_path is not None
            and self.model_name is not None
            and self.variant_name is not None
            and self.datetime_string is not None
            and self.scenario_hash_string is not None
        ):
            if self.sorting_option == SortingOptionEnum.DEEP:
                path = self.base_path / self.model_name / self.variant_name / self.datetime_string
            elif self.sorting_option == SortingOptionEnum.MASS_SIMULATION_WITH_INDEX_ENUMERATION:
                # schauen ob verzeichnis schon da und aufsteigende nummer anhängen
                directory_index = 1

                if self.further_result_folder_description is not None:
                    path = self.base_path / self.model_name / self.further_result_folder_description / (self.variant_name + "_" + str(directory_index))
                    while path.exists():
                        directory_index = directory_index + 1
                        path = self.base_path / self.model_name / self.further_result_folder_description / (self.variant_name + "_" + str(directory_index))
                else:
                    path = self.base_path / self.model_name / (self.variant_name + "_" + str(directory_index))
                    while path.exists():
                        directory_index = directory_index + 1
                        path = self.base_path / self.model_name / (self.variant_name + "_" + str(directory_index))
            elif self.sorting_option == SortingOptionEnum.MASS_SIMULATION_WITH_HASH_ENUMERATION:
                if self.further_result_folder_description is not None:
                    path = self.base_path / self.model_name / self.further_result_folder_description / (self.variant_name + "_" + self.scenario_hash_string)
                else:
                    path = self.base_path / self.model_name / (self.variant_name + "_" + self.scenario_hash_string)

            elif self.sorting_option == SortingOptionEnum.FLAT:
                path = self.base_path / (self.model_name + "_" + self.variant_name + self.datetime_string)

            check_path_length(path=str(path))
            return str(path)

        return None

    def _get_test_directory_path(self) -> Optional[str]:
        """Build the result directory for a test run, identified by the test name alone."""
        if self.base_path is None or self.test_name is None:
            return None
        path = self.base_path / "test" / self.test_name
        check_path_length(path=str(path))
        return str(path)

    def get_artifact_directory(self, category: ArtifactCategory) -> str:
        """Get (and create) the directory for a category of artifacts below the run directory."""
        run_directory = self.get_result_directory_name()
        if run_directory is None:
            raise ValueError(
                "Cannot build an artifact path because the result path provider is not configured yet. "
                "Call configure(...) or set_important_result_path_information(...) first."
            )
        artifact_directory = Path(run_directory) / category.value
        artifact_directory.mkdir(parents=True, exist_ok=True)
        check_path_length(path=str(artifact_directory))
        return str(artifact_directory)

    def get_artifact_path(self, category: ArtifactCategory, filename: str) -> str:
        """Get the full path of a single artifact file in the given category."""
        path = Path(self.get_artifact_directory(category)) / filename
        check_path_length(path=str(path))
        return str(path)


def detect_test_name() -> str:
    """Best-effort detection of the currently running test name from pytest's environment variable."""
    current_test = os.environ.get("PYTEST_CURRENT_TEST", "")
    if current_test:
        # Format is e.g. "tests/test_x.py::test_func (call)"; keep the test function/node name.
        node_id = current_test.split(" ", maxsplit=1)[0]
        return node_id.split("::")[-1]
    return "unknown_test"


def sanitize_path_component(name: str) -> str:
    """Replace characters that are problematic in file/directory names with underscores."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


def check_path_length(path: str) -> None:
    """Make sure that path name does not get too long for Windows."""

    character_limit_according_to_windows = 256
    # check if the system is windows
    is_windows = sys.platform.startswith("win")
    if is_windows and len(path) >= character_limit_according_to_windows:
        raise NameError(
            f"The path {path} exceeds the limit of 256 characters which is the limit for Windows. Please make your path shorter."
        )


def reset_for_calculation() -> None:
    """Drop the previous calculation's result directory, keeping a configuration made for this one."""
    ResultPathProviderSingleton.reset_if_stale()


register_per_calculation_reset("hisim.result_path_provider:SingletonMeta._instances", reset_for_calculation)
