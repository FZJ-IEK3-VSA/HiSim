"""Isolation contract for ``hisim.contracts``: importing any contract loads no higher layer.

Every module under ``hisim.contracts`` holds plain cross-seam data types and pure helpers so that
components, ``hisim.component``, ``hisim.setup_rules``, ``hisim.energy_system``,
``hisim.postprocessing``, and ``hisim.economics`` can exchange data without importing one another.
Importing every submodule of ``hisim.contracts`` in a fresh Python interpreter must therefore never
load any module from ``hisim.economics``, ``hisim.postprocessing``, ``hisim.components``,
``hisim.simulator``, ``hisim.setup_rules``, or ``hisim.energy_system``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Tuple

import pytest

pytestmark = pytest.mark.base

#: Top-level HiSim packages/modules that importing ``hisim.contracts`` must never load.
FORBIDDEN_PREFIXES: Tuple[str, ...] = (
    "hisim.economics",
    "hisim.postprocessing",
    "hisim.components",
    "hisim.simulator",
    "hisim.setup_rules",
    "hisim.energy_system",
)

_REPO_ROOT = Path(__file__).resolve().parents[1]


def test_importing_all_contracts_submodules_loads_no_higher_layer() -> None:
    """Import every submodule of ``hisim.contracts`` in a clean subprocess and verify isolation."""
    script = (
        "import importlib, json, pkgutil, sys\n"
        "import hisim.contracts as pkg\n"
        "imported = ['hisim.contracts']\n"
        "for info in sorted(pkgutil.iter_modules(pkg.__path__, pkg.__name__ + '.'), key=lambda m: m.name):\n"
        "    importlib.import_module(info.name)\n"
        "    imported.append(info.name)\n"
        "print(json.dumps({'imported': imported, 'loaded': sorted(sys.modules)}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(result.stdout)
    imported = payload["imported"]
    loaded = payload["loaded"]

    expected_submodules = {
        "hisim.contracts.carriers",
        "hisim.contracts.chartbase",
        "hisim.contracts.cost_errors",
        "hisim.contracts.cost_facts",
        "hisim.contracts.economics_input",
        "hisim.contracts.energy_ports",
        "hisim.contracts.evidence_vocabulary",
        "hisim.contracts.kpi_address",
        "hisim.contracts.kpi_structure",
        "hisim.contracts.port_energies",
        "hisim.contracts.provenance",
        "hisim.contracts.run_record",
        "hisim.contracts.setup_kind",
        "hisim.contracts.tariffs",
        "hisim.contracts.uncertainty",
    }
    assert expected_submodules <= set(imported), f"Missing expected contracts submodules: {sorted(expected_submodules - set(imported))}"

    offending = [
        mod
        for mod in loaded
        if any(mod == prefix or mod.startswith(prefix + ".") for prefix in FORBIDDEN_PREFIXES)
    ]
    assert not offending, (
        "Importing hisim.contracts loaded forbidden higher-layer module(s): "
        + ", ".join(offending)
    )
