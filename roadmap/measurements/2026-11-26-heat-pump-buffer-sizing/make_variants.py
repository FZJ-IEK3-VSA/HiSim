"""Write the energy-system variants of the buffer-sizing study and of the modulation prototypes into a directory.

Usage: make_variants.py <base.energy_system.yaml> <out dir>

The base is `energy_systems/household_heatpump_building_sizer.grouped.energy_system.yaml` at `85d1c6b0b`. Every
variant is that file with lines inserted after an anchor line, or one value replaced, so the output is byte for byte
what the 2026-11-26 runs read.
"""
import sys
from pathlib import Path

HEAT_LOAD_KW = 7.7808
VOLUMES_LPKW = (10, 20, 35, 50)
STORAGE_ANCHOR = "      sizing_option: SIZE_ACCORDING_TO_HEAT_PUMP\n"
HDS_CONTROLLER_ANCHOR = "    class: hisim.components.heat_distribution_system.HeatDistributionController\n    preset: building_derived\n"
HEAT_PUMP_ANCHOR = "    preset: air_water\n    config:\n      with_domestic_hot_water_preparation: true\n"
DIRECT = "    selected: metered_directly\n"
EMS = "    selected: ems_with_battery\n"


def insert_after(text, anchor, lines):
    """Return text with lines inserted after the one occurrence of anchor."""
    assert text.count(anchor) == 1, anchor
    return text.replace(anchor, anchor + lines)


def main():
    """Write base_grouped and every buffer_* variant into the out directory."""
    source, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    base = source.read_text().replace(EMS, DIRECT)
    variants = {"base_grouped": base}
    for lpkw in VOLUMES_LPKW:
        litres = round(lpkw * HEAT_LOAD_KW, 2)
        pinned = insert_after(
            base, STORAGE_ANCHOR, f"      volume_heating_water_storage_in_liter: {litres}  # {lpkw} l/kW x {HEAT_LOAD_KW} kW (study pin)\n"
        )
        variants[f"buffer_{lpkw}lpkw"] = pinned
        if lpkw in (10, 20, 50):
            variants[f"buffer_{lpkw}lpkw_radiator"] = insert_after(
                pinned, HDS_CONTROLLER_ANCHOR, "    config:\n      heating_system: RADIATOR  # study: radiator variant\n"
            )
        if lpkw in (20, 50):
            variants[f"buffer_{lpkw}lpkw_ems"] = pinned.replace(DIRECT, EMS)
            variants[f"buffer_{lpkw}lpkw_c"] = insert_after(
                pinned,
                HEAT_PUMP_ANCHOR,
                "      massflow_nominal_secondary_side_in_kg_per_s: 0.3723  # 7780.75 W over c x 5 K (prototype C)\n"
                "      minimum_thermal_output_power_in_watt: 1945.0  # 0.25 x 7780.75 W (Q2)\n",
            )
    for name, text in variants.items():
        (out / f"{name}.energy_system.yaml").write_text(text)


main()
