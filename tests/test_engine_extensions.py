"""The simulator's engine extensions: an installed package takes part in a run through two hooks, and a run that asks
for Rust twins without one is refused (:mod:`hisim.engine_extensions`)."""

from types import SimpleNamespace
from typing import Any, List

import pytest

from hisim import engine_extensions

pytestmark = pytest.mark.base


def simulator_asking_for(twins: List[str]) -> Any:
    """A stand-in for a connected simulator whose parameters name ``twins``."""
    return SimpleNamespace(_simulation_parameters=SimpleNamespace(rust_twins=twins))


def test_a_run_without_extensions_and_without_twins_runs_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """No extension installed and no twin asked for: nothing is prepared and nothing is refused."""
    monkeypatch.setattr(engine_extensions, "installed_extensions", lambda: [])
    extensions = engine_extensions.prepare_run(simulator_asking_for([]))
    assert not extensions
    engine_extensions.finish_run(extensions)


def test_a_run_asking_for_twins_without_an_extension_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Twins named but no extension installed: the run is refused and the message names the twins and the fix."""
    monkeypatch.setattr(engine_extensions, "installed_extensions", lambda: [])
    with pytest.raises(ValueError, match=r"\['heat_pump'\].*install hisim-rust"):
        engine_extensions.prepare_run(simulator_asking_for(["heat_pump"]))


def test_every_extension_prepares_the_run_and_finishes_it_in_reverse_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each installed extension's ``prepare_run`` sees the simulator, and the run finishes them last-prepared first."""
    calls: List[str] = []

    def extension(name: str) -> Any:
        return SimpleNamespace(
            __name__=name, prepare_run=lambda simulator: calls.append(f"prepare {name}"), finish_run=lambda: calls.append(f"finish {name}")
        )

    monkeypatch.setattr(engine_extensions, "installed_extensions", lambda: [extension("a"), extension("b")])
    extensions = engine_extensions.prepare_run(simulator_asking_for(["*"]))
    engine_extensions.finish_run(extensions)
    assert calls == ["prepare a", "prepare b", "finish b", "finish a"]
