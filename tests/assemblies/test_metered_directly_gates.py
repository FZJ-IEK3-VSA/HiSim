"""Build-only gates for the metered_directly shape (``assemblies_spec.md`` §13 step 5, D34).

Each row of :data:`~hisim.energy_system.assemblies.twins.COMPOSED_TWINS` is derived from its composed file by
:func:`~hisim.energy_system.assemblies.twins.metered_directly_shape` — the battery and control imports and the
optional bindings naming them dropped — built without a simulation, and compared by the gates' component and sequence
checks with the flat expansion of the grouped twin's ``metered_directly`` option. The twin's meter feeds are
hand-written, so building the composed file selects the same feeds its meter class declares; no day is simulated.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Tuple

import pytest
import yaml

from hisim.energy_system.assemblies.testing.isolation import SIMULATION_PARAMETERS
from hisim.energy_system.assemblies.twins import COMPOSED_TWINS, ComposedTwin, metered_directly_shape
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.energy_system.groups import expand_groups
from hisim.energy_system.loader import dump_energy_system, load_energy_system
from tests.assemblies.test_twin_gates import gate
from tests.assemblies.twin_gate import ENERGY_SYSTEMS, Run, TwinGate, check_components, check_sequence

#: The grouped twin's variant and the option whose flat shape the gates compare with the composed file.
ELECTRICITY_MANAGEMENT = "electricity_management"
METERED_DIRECTLY = "metered_directly"


def grouped_twin_metered_directly(stem: str) -> Dict[str, Any]:
    """The flat expanded document of the grouped twin's ``metered_directly`` option for ``stem``."""
    grouped = yaml.safe_load((ENERGY_SYSTEMS / f"{stem}.grouped.energy_system.yaml").read_text(encoding="utf-8"))
    grouped["variants"][ELECTRICITY_MANAGEMENT]["selected"] = METERED_DIRECTLY
    model = load_energy_system(yaml.safe_dump(grouped, sort_keys=False))
    expanded, _ = expand_groups(model)
    document: Dict[str, Any] = yaml.safe_load(dump_energy_system(expanded))
    return document


def metered_directly_gate(stem: str) -> TwinGate:
    """The build-only gate of the composed twin ``stem`` against its twin's ``metered_directly`` option."""
    base = gate(stem)
    twin_document = grouped_twin_metered_directly(stem)
    return TwinGate(
        base.entry,
        neutral_swaps=base.neutral_swaps,
        g7_component=None,
        g7_line=None,
        twin_document=twin_document,
    )


def build_metered_directly(entry: ComposedTwin, directory: Path) -> Dict[str, Any]:
    """Build the derived metered_directly composed file in ``directory`` and return its document as built."""
    derived = metered_directly_shape(load_energy_system(ENERGY_SYSTEMS / entry.composed))
    path = directory / entry.composed
    path.write_text(dump_energy_system(derived), encoding="utf-8")
    parameters = SimulationParametersReader.build(dict(SIMULATION_PARAMETERS), str(directory / "parameters"))
    built = build_energy_system(path, parameters)
    document: Dict[str, Any] = yaml.safe_load(dump_energy_system(built.model))
    return document


@pytest.fixture(scope="module", name="metered_directly_built", params=sorted(COMPOSED_TWINS))
def fixture_metered_directly_built(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Tuple[TwinGate, Run]:
    """The metered_directly gate and its built composed document, once per family."""
    build_gate = metered_directly_gate(request.param)
    document = build_metered_directly(build_gate.entry, tmp_path_factory.mktemp(f"{request.param}_metered_directly"))
    return build_gate, Run(document=document)


@pytest.mark.assemblies
def test_the_metered_directly_shape_is_the_twins_option(metered_directly_built: Tuple[TwinGate, Run]) -> None:
    """Catches a composed import, optional binding or meter feed that differs from the twin's metered_directly."""
    metered_gate, composed = metered_directly_built
    check_components(metered_gate, {"composed": composed})


@pytest.mark.assemblies
def test_the_metered_directly_sequence_is_the_twins_up_to_the_neutral_swap(
    metered_directly_built: Tuple[TwinGate, Run]
) -> None:
    """Catches an evaluation order other than the metered_directly twin's up to its neutral buffer-cylinder swap."""
    metered_gate, composed = metered_directly_built
    check_sequence(metered_gate, {"composed": composed})
