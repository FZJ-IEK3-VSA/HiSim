"""Extensions that take part in a run from outside HiSim: the hooks of the simulator a separately installed package
registers itself under.

HiSim's Rust twins live in their own repository, ``hisim-rust``, which pins the HiSim commit it was converted from.
Installed, it registers a module under the entry-point group :data:`GROUP`; the simulator calls that module's
``prepare_run(simulator)`` once the system is connected and its ``finish_run()`` after the last step. Such an
extension may attach twins to the components, record traces, or run the time steps on its own loop; HiSim itself
imports nothing of it. Without an installed extension nothing changes, except that a run whose parameters ask for Rust
twins (``SimulationParameters.rust_twins``) is refused, since nothing could honour them.

A package registers its module in its packaging metadata, for example in ``pyproject.toml``::

    [project.entry-points."hisim.engine_extensions"]
    rust = "hisim_rust"
"""

from importlib import metadata
from types import ModuleType
from typing import Any, List

#: The entry-point group an extension registers its module under.
GROUP = "hisim.engine_extensions"


def installed_extensions() -> List[ModuleType]:
    """Return the module of every installed extension, in the order of their entry-point names.

    Returns:
        The modules, each with ``prepare_run(simulator)`` and ``finish_run()``.
    """
    entry_points = sorted(metadata.entry_points(group=GROUP), key=lambda entry_point: entry_point.name)
    return [entry_point.load() for entry_point in entry_points]


def prepare_run(simulator: Any) -> List[ModuleType]:
    """Let every installed extension prepare a connected simulator's run, and refuse a run asking for twins without one.

    Args:
        simulator: The simulator, its components connected.

    Returns:
        The extensions that prepared the run; :func:`finish_run` is to be called with them after the last step.

    Raises:
        ValueError: If the simulation parameters name Rust twins and no extension is installed.
    """
    extensions = installed_extensions()
    twins = list(getattr(simulator._simulation_parameters, "rust_twins", None) or [])  # pylint: disable=protected-access
    if twins and not extensions:
        raise ValueError(
            f"The simulation parameters ask for the Rust twins {twins}, but no engine extension is installed "
            f"(entry-point group {GROUP!r}); install hisim-rust, or leave rust_twins empty to run every component in Python."
        )
    for extension in extensions:
        extension.prepare_run(simulator)
    return extensions


def finish_run(extensions: List[ModuleType]) -> None:
    """Let every extension that prepared the run finish it, in reverse order.

    Args:
        extensions: What :func:`prepare_run` returned.
    """
    for extension in reversed(extensions):
        extension.finish_run()
