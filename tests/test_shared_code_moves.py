"""The shared-code move left no compatibility name in the modules that are free to change.

``HeatDistributionSystemType`` and ``HeatingMode`` live in :mod:`hisim.loadtypes`; the remaining shared
types live in :mod:`hisim.components.shared`. The occupancy connector is a forbidden path for this bead, so the
three old modules it imports keep a temporary ``DeprecationWarning`` shim until the connector may be edited;
every other old module must not expose the moved names at all.
"""

import subprocess
import sys

import pytest

from hisim.components import configuration, dual_circuit_system, heat_distribution_system, heating_curve
from hisim.components import lpg_car_information, lpg_local_time
from hisim.components.shared import CarProfileHandover, GenericCarInformation, HouseholdWarmWaterDemandConfig, LpgLocalTime


@pytest.mark.base
@pytest.mark.parametrize(
    ("module", "name"),
    [
        (dual_circuit_system, "HeatingMode"),
        (dual_circuit_system, "SetTemperatureConfig"),
        (heat_distribution_system, "HeatDistributionSystemType"),
        (heating_curve, "HeatDistributionSystemType"),
    ],
)
def test_old_component_modules_no_longer_expose_moved_names(module: object, name: str) -> None:
    """The modules that were free to change do not keep an alias of a moved shared type."""
    assert not hasattr(module, name)


@pytest.mark.base
def test_temp_shims_warn_and_forward_to_the_new_modules() -> None:
    """The forbidden connector's three old import paths still work, warn, and return the moved objects."""
    with pytest.warns(DeprecationWarning, match="compatibility shim"):
        assert configuration.HouseholdWarmWaterDemandConfig is HouseholdWarmWaterDemandConfig
    with pytest.warns(DeprecationWarning, match="compatibility shim"):
        assert lpg_car_information.GenericCarInformation is GenericCarInformation
    with pytest.warns(DeprecationWarning, match="compatibility shim"):
        assert lpg_car_information.CarProfileHandover is CarProfileHandover
    with pytest.warns(DeprecationWarning, match="compatibility shim"):
        assert lpg_local_time.LpgLocalTime is LpgLocalTime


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
