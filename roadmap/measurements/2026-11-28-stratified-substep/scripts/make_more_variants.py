"""Write the energy-system variants of E1 to E4 that gen_variants.py and the solar-94 make_variants.py do not write.

Usage: make_more_variants.py <E1 systems dir> <solar-94 systems dir> <out dir>

<E1 systems dir> holds what scripts/gen_variants.py writes (`{gas,hp}_mixed`, `_strat_sub`, `_strat_single`);
<solar-94 systems dir> what `../2026-11-28-stratified-solar-94/scripts/make_variants.py` writes (`<case>_mixed`,
`<case>_strat` for the six #94 cases). The out dir receives the record's former layout: `systems/` (E1's fixed 60 s
sub-steps and the stack with the hot-water part-load fraction), `upward/systems/` and `upward/systems/layers/` (E2),
`combined/systems/` (E3) and `solar94/` (E4's sensitivity runs). Every variant is a base with one or two lines
changed, so the output is byte for byte what the runs of 2026-11-28 read.
"""
import sys
from pathlib import Path

SUFFIX = ".energy_system.yaml"
SUBSTEPS = "      substeps_enabled: true\n"
LONGEST_60 = "      longest_substep_in_seconds: 60.0\n"
PLR_ANCHOR = "MoreAdvancedHeatPumpHPLibControllerDHW\n    preset: standard\n    inputs:\n"
PLR_LINE = "      - MoreAdvancedHeatPumpHPLib\n"
CASES = ("gas0", "gas4", "gas6", "gas10", "hp4", "hp10")


def once(text, old, new):
    """Replace the one occurrence of old with new."""
    assert text.count(old) == 1, old
    return text.replace(old, new)


def renamed(text, change):
    """Return text with its name line rewritten by change(old name)."""
    lines = text.split("\n")
    index = next(i for i, line in enumerate(lines) if line.startswith("name: "))
    lines[index] = "name: " + change(lines[index][len("name: "):])
    return "\n".join(lines)


def layers(text, count):
    """Return text with the cylinder's number of layers set to count."""
    for old in ("      number_of_layers: 5\n", "      number_of_layers: 10\n"):
        if old in text:
            return once(text, old, f"      number_of_layers: {count}\n")
    raise AssertionError("no number_of_layers")


def substep_rule(text, rule):
    """Return text with the cylinder's sub-step rule stated after substeps_enabled."""
    return once(text, SUBSTEPS, SUBSTEPS + f"      substep_rule: {rule}\n")


def with_plr(text):
    """Return text with the heat pump wired into its hot-water controller (the part-load fraction of PR #1299)."""
    return once(text, PLR_ANCHOR, PLR_ANCHOR + PLR_LINE)


def combined(text):
    """Return the combined-rule copy of a fixed-length n20 variant."""
    text = renamed(text, lambda name: name[: -len("_fix_n20")] + "_comb_n20")
    return once(text, "      substep_rule: FIXED_LENGTH\n", "      substep_rule: COMBINED\n")


def main():
    """Read both bases and write every variant."""
    e1, solar, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    read = {path.name[: -len(SUFFIX)]: path.read_text() for directory in (e1, solar) for path in directory.glob("*" + SUFFIX)}
    files = {}
    for twin in ("gas", "hp"):
        fix60 = once(renamed(read[f"{twin}_strat_sub"], lambda name: name[: -len("sub")] + "fix60"), SUBSTEPS, SUBSTEPS + LONGEST_60)
        files[f"systems/{twin}_strat_fix60"] = fix60
        upward_fix60 = substep_rule(fix60, "FIXED_LENGTH")
        files[f"upward/systems/{twin}_strat_fix60"] = upward_fix60
        files[f"upward/systems/{twin}_strat_fix300"] = once(
            renamed(upward_fix60, lambda name: name[: -len("fix60")] + "fix300"), LONGEST_60, LONGEST_60.replace("60.0", "300.0")
        )
        files[f"upward/systems/{twin}_strat_upward"] = substep_rule(
            renamed(read[f"{twin}_strat_sub"], lambda name: name[: -len("sub")] + "upward"), "UPWARD_ONLY"
        )
        files[f"upward/systems/{twin}_mixed"] = read[f"{twin}_mixed"]
    plr = with_plr(renamed(files["systems/hp_strat_fix60"], lambda name: name + "_plr"))
    files["systems/hp_strat_fix60_plr"] = plr
    for count in (5, 10, 20, 40):
        files[f"upward/systems/layers/hh_n{count}"] = layers(files["upward/systems/hp_strat_fix60"], count)
        files[f"upward/systems/layers/hp4_n{count}"] = layers(read["hp4_strat"], count)
    files["combined/systems/gas_mixed"] = read["gas_mixed"]
    files["combined/systems/hp_mixed_plr"] = with_plr(renamed(read["hp_mixed"], lambda name: name + "_plr"))
    files["combined/systems/gas_fix_n20"] = layers(renamed(files["upward/systems/gas_strat_fix60"], lambda name: name + "_gas_fix_n20"), 20)
    files["combined/systems/hp_fix_n20"] = layers(substep_rule(renamed(plr, lambda name: name + "_hp_fix_n20"), "FIXED_LENGTH"), 20)
    for case in CASES:
        files[f"combined/systems/{case}_mixed"] = read[f"{case}_mixed"]
        files[f"combined/systems/{case}_fix_n20"] = layers(
            substep_rule(renamed(read[f"{case}_strat"], lambda name, case=case: name + f"_{case}_fix_n20"), "FIXED_LENGTH"), 20
        )
    for name in ("gas", "hp", *CASES):
        files[f"combined/systems/{name}_comb_n20"] = combined(files[f"combined/systems/{name}_fix_n20"])
    files["solar94/hp4_strat_n10"] = layers(read["hp4_strat"], 10)
    files["solar94/hp4_strat_300l"] = once(read["hp4_strat"], LONGEST_60, LONGEST_60 + "      volume_heating_water_storage_in_liter: 300.0\n")
    files["solar94/hp4_strat_top40"] = once(
        read["hp4_strat"], LONGEST_60, LONGEST_60 + "      primary_coil_outlet_height_as_fraction_of_height: 0.7\n"
    )
    for name, text in files.items():
        path = out / (name + SUFFIX)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


main()
