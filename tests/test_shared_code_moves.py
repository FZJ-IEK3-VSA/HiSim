"""The shared-code move left no compatibility alias or shim module in the old paths.

``HeatDistributionSystemType`` and ``HeatingMode`` live in :mod:`hisim.loadtypes`; the remaining shared
types live in :mod:`hisim.components.shared`. No old component module exposes the moved names, and the
old standalone ``lpg_car_information`` and ``lpg_local_time`` modules are removed. The LPG helpers that moved on to
:mod:`hisim.lpg` left nothing behind either.
"""

import importlib
import subprocess
import sys

import pytest

from hisim.components import configuration, dual_circuit_system, heat_distribution_system, heating_curve


@pytest.mark.base
@pytest.mark.parametrize(
    ("module", "name"),
    [
        (configuration, "HouseholdWarmWaterDemandConfig"),
        (dual_circuit_system, "HeatingMode"),
        (dual_circuit_system, "SetTemperatureConfig"),
        (heat_distribution_system, "HeatDistributionSystemType"),
        (heating_curve, "HeatDistributionSystemType"),
    ],
)
def test_old_component_modules_no_longer_expose_moved_names(module: object, name: str) -> None:
    """The old component modules do not keep an alias of any moved shared type."""
    assert not hasattr(module, name)


@pytest.mark.base
@pytest.mark.parametrize(
    "module_name",
    [
        "hisim.components.lpg_car_information",
        "hisim.components.shared.lpg_car_information",
        "hisim.components.lpg_local_time",
        "hisim.components.shared.lpg_local_time",
        "hisim.components.pylpg_workspace",
        "hisim.components.loadprofilegenerator_utsp_connector",
        "hisim.components.lpg_duplicate_seeding",
        "hisim.lpg.duplicate_seeding",
    ],
)
def test_old_shared_helper_modules_are_removed(module_name: str) -> None:
    """The old LPG helper modules no longer exist under ``hisim.components``; they live in :mod:`hisim.lpg`."""
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module_name)


@pytest.mark.base
def test_shared_package_imports_no_other_component_module() -> None:
    """Importing shared code loads only the shared package, no sibling component or the repository."""
    probe = (
        "import sys; import hisim.components.shared; "
        "loaded = sorted(m for m in sys.modules if "
        "(m.startswith('hisim.components.') and m != 'hisim.components.shared') "
        "or m == 'hisim.sim_repository'); "
        "print(' '.join(loaded))"
    )
    loaded = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True).stdout.split()

    assert loaded == []
