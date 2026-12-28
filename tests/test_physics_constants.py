"""Regression tests for ``hisim.physics_constants``: pinned values of the carriers, and that it needs no component."""

import subprocess
import sys

import pytest

from hisim.loadtypes import LoadTypes
from hisim.physics_constants import PhysicsConfig

pytestmark = pytest.mark.base


class TestPhysicsConfigPinnedValues:
    """Pin every public constant and carrier entry of ``PhysicsConfig`` against accidental drift."""

    def test_class_constants_match_baseline(self) -> None:
        """Any drift in the heating values or bulk densities would break cost and balance parity."""
        assert PhysicsConfig.PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG == 18e6
        assert PhysicsConfig.PELLETS_BULK_DENSITY_IN_KG_PER_M3 == 650
        assert PhysicsConfig.PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3 == 11700000000.0
        assert PhysicsConfig.WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG == 15.6e6
        assert PhysicsConfig.WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3 == 268
        assert PhysicsConfig.WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3 == 4180800000.0
        assert PhysicsConfig.DIESEL_LOWER_HEATING_VALUE_IN_KWH_PER_LITER == 9.8

    @pytest.mark.parametrize(
        ("carrier", "density", "lhv_m3", "hhv_m3", "cp_j", "spec_vol", "lhv_kg", "hhv_kg", "cp_wh"),
        [
            (
                LoadTypes.GAS,
                0.7175,
                35895000.0,
                39819000.0,
                2190,
                1 / 0.7175,
                35895000.0 / 0.7175,
                39819000.0 / 0.7175,
                2190 / 3600,
            ),
            (
                LoadTypes.GREEN_HYDROGEN,
                0.08989,
                10783000.0,
                12745000.0,
                14200,
                1 / 0.08989,
                10783000.0 / 0.08989,
                12745000.0 / 0.08989,
                14200 / 3600,
            ),
            (
                LoadTypes.OIL,
                830.0,
                35358000000.0,
                37682000000.0,
                1970,
                1 / 830.0,
                42600000.0,
                45400000.0,
                1970 / 3600,
            ),
            (
                LoadTypes.PELLETS,
                650,
                11700000000.0,
                11700000000.0,
                2500,
                1 / 650,
                18000000.0,
                18000000.0,
                2500 / 3600,
            ),
            (
                LoadTypes.WOOD_CHIPS,
                268,
                4180800000.0,
                4180800000.0,
                2000,
                1 / 268,
                15600000.0,
                15600000.0,
                2000 / 3600,
            ),
            (
                LoadTypes.WATER,
                992.0,
                0,
                0,
                4180.0,
                1 / 992.0,
                0.0,
                0.0,
                4180.0 / 3600,
            ),
        ],
    )
    def test_energy_carrier_properties_match_baseline(
        self,
        carrier: LoadTypes,
        density: float,
        lhv_m3: float,
        hhv_m3: float,
        cp_j: float,
        spec_vol: float,
        lhv_kg: float,
        hhv_kg: float,
        cp_wh: float,
    ) -> None:
        """Any changed init or derived carrier property fails here so simulation and cost values stay invariant."""
        props = PhysicsConfig.get_properties_for_energy_carrier(carrier)
        assert props.density_in_kg_per_m3 == density
        assert props.lower_heating_value_in_joule_per_m3 == lhv_m3
        assert props.higher_heating_value_in_joule_per_m3 == hhv_m3
        assert props.specific_heat_capacity_in_joule_per_kg_per_kelvin == cp_j
        assert props.specific_volume_in_m3_per_kg == pytest.approx(spec_vol, rel=1e-12)
        assert props.lower_heating_value_in_joule_per_kg == pytest.approx(lhv_kg, rel=1e-12)
        assert props.higher_heating_value_in_joule_per_kg == pytest.approx(hhv_kg, rel=1e-12)
        assert props.specific_heat_capacity_in_watthour_per_kg_per_kelvin == pytest.approx(cp_wh, rel=1e-12)

    def test_unsupported_energy_carrier_raises_value_error(self) -> None:
        """An unimplemented carrier must fail fast with ValueError instead of returning wrong properties."""
        with pytest.raises(ValueError, match="not implemented in PhysicsConfig"):
            PhysicsConfig.get_properties_for_energy_carrier(LoadTypes.ELECTRICITY)


def test_importing_physics_constants_does_not_import_components() -> None:
    """Importing ``hisim.physics_constants`` in a fresh process must not pull any ``hisim.components`` module."""
    code = (
        "import sys, hisim.physics_constants; "
        "leaked = sorted(m for m in sys.modules if m == 'hisim.components' or m.startswith('hisim.components.')); "
        "assert not leaked, f'Unexpected component imports: {leaked}'"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"Subprocess failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
