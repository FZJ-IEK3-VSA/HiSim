"""Unit tests for the HPC-harness runners and submit-script discovery helpers."""

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.hpcharness

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


# ------------------------------------------------- energy-system submit script


def test_find_energy_systems_filters_by_name_and_prefers_composed(tmp_path):
    """find_energy_systems keeps matching files and prefers composed over a flat twin of the same stem."""
    sys.path.insert(0, str(SCRIPTS / "hpc_harness"))
    from submit_energy_systems import find_energy_systems  # pylint: disable=import-error

    for name in ("household_gas_building_sizer.energy_system.yaml",
                 "household_gas_building_sizer.composed.energy_system.yaml",
                 "Household_HP_Building_Sizer.energy_system.yaml",
                 "basic_household.energy_system.yaml",
                 "household_gas_building_sizer.py",
                 "notes.txt"):
        (tmp_path / name).write_text("", encoding="utf-8")
    found = {p.name for p in find_energy_systems(tmp_path, "building_sizer")}
    # case-insensitive; composed wins over flat for the same stem, .py and non-matching files excluded
    assert found == {"Household_HP_Building_Sizer.energy_system.yaml",
                     "household_gas_building_sizer.composed.energy_system.yaml"}


def test_submit_energy_systems_dry_run_builds_one_job_per_matching_system(tmp_path, capsys):
    """main() --dry-run resolves each matching energy system once and lists one job per household.

    Guards the jobs loop (resolve() cached per file, str(sim_params) hoisted out of the
    loop) against regressions: it must select one file per matching household (preferring
    *.composed.energy_system.yaml), strip the suffix for the label, report the shared
    sim-params name, and short-circuit before contacting the harness server.
    """
    sys.path.insert(0, str(SCRIPTS / "hpc_harness"))
    from submit_energy_systems import main  # pylint: disable=import-error

    for name in ("alpha_building_sizer.energy_system.yaml",
                 "alpha_building_sizer.composed.energy_system.yaml",
                 "beta_building_sizer.energy_system.yaml",
                 "basic_household.energy_system.yaml"):
        (tmp_path / name).write_text("", encoding="utf-8")
    sim_params_name = "test_dry_run.simulation.yaml"
    (tmp_path / sim_params_name).write_text("", encoding="utf-8")

    rc = main([
        "--energy-system-dir", str(tmp_path),
        "--name-filter", "building_sizer",
        "--sim-params", sim_params_name,
        "--dry-run",
    ])

    assert rc == 0
    out = capsys.readouterr().out
    # two matching households, labels strip .composed.energy_system.yaml / .energy_system.yaml
    assert "  - alpha_building_sizer" in out
    assert "  - beta_building_sizer" in out
    assert "basic_household" not in out
    assert "2 energy system" in out
    assert sim_params_name in out
    assert "nothing submitted" in out
