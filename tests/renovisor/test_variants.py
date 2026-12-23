"""T-MAP, T-VAR, T-ENV, T-OCC, T-FLAT, T-FALL, T-SER, T-PAIR: the refurbishment-variants document.

The document says what TABULA's usual (``002``) and advanced (``003``) refurbishment are for every house a
request can be placed in, as occurrences of the contract's measures. Its spec, schema and worked example are
the interface bundle ``hisim/renovisor/interface/``. The document builds in about two seconds, once per module.

The expected values come from the TABULA table itself (the row's columns, read by hand for ``IE.N.SFH.05``) and
from the owner's decisions of 2026-12-04, 2026-12-05 and 2026-12-11: the derived thicknesses (1/U_row - 1/U_001) x
0.035 W/(m K), the four thicknesses the code's own words state, the pane rule by U-value.
"""

import copy
import dataclasses
import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest
from jsonschema import Draft202012Validator

from hisim.renovisor.__main__ import RenovisorCommandLine
from hisim.renovisor.interface import InterfaceFiles
from hisim.renovisor.request import SemanticChecks
from hisim.renovisor.tabula import ArchetypeEnvelope, TabulaIndex
from hisim.renovisor.variants import (
    Occurrences,
    RefurbishmentVariants,
    SubElement,
    SubElementFigures,
    TabulaCell,
    TabulaMeasureEntry,
    TabulaMeasures,
    VariantsError,
)
from hisim.renovisor.vocabulary import ThermalElement


@pytest.fixture(scope="module", name="document")
def fixture_document() -> RefurbishmentVariants:
    """Build the document once for the module."""
    return RefurbishmentVariants.build()


def bands(document: RefurbishmentVariants) -> Iterator[Tuple[str, str, Dict[str, Any]]]:
    """Yield ``(country, typology, band entry)`` for every band of the document."""
    for country in document.body["countries"]:
        for typology in country["typologies"]:
            for band in typology["bands"]:
                yield country["country_code"], typology["tabula_building_type"], band


def band_of(document: Dict[str, Any], country: str, typology: str, number: str) -> Dict[str, Any]:
    """Return one band entry of a document body."""
    for country_entry in document["countries"]:
        for typology_entry in country_entry["typologies"]:
            for band in typology_entry["bands"]:
                if (country_entry["country_code"], typology_entry["tabula_building_type"], band["band"]) == (country, typology, number):
                    return dict(band)
    raise KeyError(f"{country}.N.{typology}.{number}")


def measure_entries(document: RefurbishmentVariants) -> List[Tuple[str, Dict[str, Any]]]:
    """Return ``(variant code, measure entry)`` for every measure entry of the document."""
    found: List[Tuple[str, Dict[str, Any]]] = []
    for _, _, band in bands(document):
        for variant in band["variants"].values():
            for element in variant["elements"].values():
                found.extend((variant["tabula_code"], entry) for entry in element["measures"])
    return found


def layer_resistance(entry: Dict[str, Any]) -> float:
    """Return the resistance in m2K/W of the layer an insulation entry publishes: its thickness over its conductivity.

    A cavity fill states no ``thickness_in_mm`` (the contract derives it from the cavity's width), so the row's
    thickness stands in, as the prefill states it as the cavity's width.
    """
    thickness_in_mm = entry["options"].get("thickness_in_mm", entry["tabula"]["insulation_thickness_in_mm"])
    return float(thickness_in_mm / 1000 / entry["options"]["declared_thermal_conductivity_in_w_per_m_k"])


def insulation_entries(document: RefurbishmentVariants) -> List[Tuple[str, Dict[str, Any]]]:
    """Return the measure entries of roof, wall and floor parts: the ones with an insulation thickness."""
    return [(code, entry) for code, entry in measure_entries(document) if entry["tabula"]["insulation_thickness_in_mm"] is not None]


@pytest.mark.base
class TestTheMappingFile:
    """T-MAP: ``tabula_measures.yaml`` against the selectable rows, the catalogue and materials.yaml, both ways."""

    def test_the_file_has_no_problem(self) -> None:
        """Every code is mapped, every entry used, every measure, option and material is the contract's."""
        assert not TabulaMeasures.problems()

    def test_the_selectable_refurbished_rows_use_61_codes_and_the_file_maps_exactly_those(self) -> None:
        """140 refurbished rows (IE 48, NL 44, ES 48) use 44 codes and 17 Spanish ones, zero-area parts included.

        Spain counts although it is still refused, so its mapping is right before it is served.
        """
        rows = TabulaMeasures.selectable_refurbished_rows()
        used = {row[f"Code_Measure_{sub_element.value}"] for row in rows for sub_element in SubElement} - {"0"}

        assert len(rows) == 140
        assert sum(1 for row in rows if row[TabulaIndex.CODE_COLUMN].startswith("ES.")) == 48
        assert sum(1 for row in rows if row[TabulaIndex.CODE_COLUMN].startswith("IE.")) == 48
        assert len(used) == 61
        assert len([code for code in used if code.startswith("ES.")]) == 17
        assert used == set(TabulaMeasures.entries())

    def test_a_code_without_an_entry_fails_the_build(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A changed TABULA table that introduces a code fails HiSim's build, not a run."""
        entries = dict(TabulaMeasures.entries())
        del entries["NL.Wall.Ins.02"]
        monkeypatch.setattr(TabulaMeasures, "entries", classmethod(lambda cls: entries))

        assert TabulaMeasures.problems() == ("'NL.Wall.Ins.02': used by a selectable refurbished row, and the mapping file has no entry",)
        with pytest.raises(VariantsError, match="NL.Wall.Ins.02"):
            RefurbishmentVariants.build()

    def test_an_entry_no_row_uses_fails_the_build(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An entry for a code the table no longer has is stale and has to go."""
        entries = dict(TabulaMeasures.entries())
        entries["IE.Wall.Fill Bead 7cm.01"] = TabulaMeasureEntry(code="IE.Wall.Fill Bead 7cm.01", measure="cavity_wall_insulation")
        monkeypatch.setattr(TabulaMeasures, "entries", classmethod(lambda cls: entries))

        assert TabulaMeasures.problems() == ("'IE.Wall.Fill Bead 7cm.01': an entry no selectable refurbished row uses",)

    @pytest.mark.parametrize(
        "code, change, expected",
        [
            ("IE.Wall.Wall U = 0.14.01", {"derive_thickness": False}, "derive_thickness is False, but the rows state d = 0"),
            ("NL.Wall.Ins.02", {"derive_thickness": True}, "derive_thickness is True, but the rows state d > 0"),
            ("IE.Roof.Roof U=0.10.00", {"thickness_in_mm": 350}, "thickness_in_mm is stated, but the rows state d = 0"),
            ("IE.Wall.EWI - 100mm EPS.01", {"material": "eps_beads"}, "materials.yaml has no row 'eps_beads' that lists external_insulation"),
            ("NL.Window.Ins.02", {"options": {"glazing_panes": 4}}, "4 is not a value of windows.glazing_panes"),
            ("IE.Wall.Fill Bead10cm.01", {"options": {"thickness_in_mm": 100}}, "cavity_wall_insulation takes no option 'thickness_in_mm'"),
            ("NL.Floor.Ins.02", {"measure": "external_insulation"}, "external_insulation insulates the facade, not the floor"),
            ("NL.Door.Ins.02", {"measure": "front_door"}, "'front_door' is neither a catalogue measure nor one of the rules"),
        ],
    )
    def test_an_entry_the_row_or_the_contract_contradicts_is_a_problem(
        self, monkeypatch: pytest.MonkeyPatch, code: str, change: Dict[str, Any], expected: str
    ) -> None:
        """Each rule of the two-way check, broken once on a real entry."""
        entries = dict(TabulaMeasures.entries())
        entries[code] = dataclasses.replace(entries[code], **change)
        monkeypatch.setattr(TabulaMeasures, "entries", classmethod(lambda cls: entries))

        problems = TabulaMeasures.problems()

        assert problems
        assert all(code in problem for problem in problems)
        assert any(expected in problem for problem in problems)

    def test_the_two_rules_resolve_by_the_rows_roof_type_and_cellar_condition(self) -> None:
        """UC rolled-out attic, FR warm roof, TR rafters; N basement ceiling, - solid ground floor."""
        entry = TabulaMeasures.entries()["NL.Floor.Ins.01"]
        roof = TabulaMeasures.entries()["NL.Roof.Ins.01"]

        assert TabulaMeasures.resolve(entry, {"Code_CellarCond": "N"})[0] == "basement_ceiling_insulation"
        assert TabulaMeasures.resolve(entry, {"Code_CellarCond": "-"})[0] == "solid_ground_floor_insulation"
        assert [TabulaMeasures.resolve(roof, {"Code_RoofType": kind})[0] for kind in ("UC", "FR", "TR")] == [
            "rolled_out_attic_insulation",
            "warm_roof_insulation",
            "rafter_insulation",
        ]
        with pytest.raises(VariantsError, match="Code_CellarCond is 'H'"):
            TabulaMeasures.resolve(entry, {"Code_CellarCond": "H", TabulaIndex.CODE_COLUMN: "XX"})

    def test_an_entry_with_an_unknown_key_is_refused(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A misspelt key would otherwise be ignored and its value lost."""
        mapping = tmp_path / "tabula_measures.yaml"
        mapping.write_text('codes:\n  "NL.Wall.Ins.02":\n    measure: external_insulation\n    thickness: 130\n', encoding="utf-8")
        monkeypatch.setattr(TabulaMeasures, "PATH", mapping)
        TabulaMeasures.entries.cache_clear()
        try:
            with pytest.raises(VariantsError, match="unknown keys \\['thickness'\\]"):
                TabulaMeasures.entries()
        finally:
            monkeypatch.undo()
            TabulaMeasures.entries.cache_clear()


@pytest.mark.base
class TestTheDocument:
    """T-VAR, T-ENV, T-FALL: every selectable band, three variants each, with the values the simulation uses."""

    def test_it_validates_against_the_shipped_schema(self, document: RefurbishmentVariants) -> None:
        """The schema of the interface bundle is strict, so a key the generator invents fails here."""
        Draft202012Validator(InterfaceFiles.variants_schema()).validate(document.body)

    def test_it_lists_every_band_of_the_served_countries_once_with_three_variants(self, document: RefurbishmentVariants) -> None:
        """IE SFH 10, TH 9, AB 6 and NL SFH, TH, MFH, AB 6 each: 49 bands; ES is refused."""
        listed = [(country, typology, band["band"]) for country, typology, band in bands(document)]
        expected = [
            (country, typology, band.band)
            for country in ("IE", "NL")
            for typology in ("SFH", "TH", "MFH", "AB")
            for band in TabulaIndex.bands().get((country, typology), ())
        ]

        assert listed == expected
        assert len(listed) == 49
        assert all(list(band["variants"]) == ["unrenovated", "usual_refurb", "advanced_refurb"] for _, _, band in bands(document))
        assert document.body["unsupported_countries"] == [
            {
                "country_code": "ES",
                "problem_code": "location.country.unsupported",
                "note": SemanticChecks.unsupported_country_message("ES"),
            }
        ]

    def test_every_variant_carries_the_envelope_the_building_uses(self, document: RefurbishmentVariants) -> None:
        """Rule 5: the element U-values, infiltration and surcharge are ``ArchetypeEnvelope``'s, bit for bit."""
        variants = [variant for _, _, band in bands(document) for variant in band["variants"].values()]

        assert len(variants) == 147
        for variant in variants:
            envelope = ArchetypeEnvelope.of(variant["tabula_code"], 100.0)
            assert variant["air_infiltration_rate_per_hour"] == envelope.air_infiltration_rate_per_hour
            assert variant["thermal_bridging_surcharge_in_watt_per_m2_per_kelvin"] == envelope.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin
            for element in ThermalElement:
                assert variant["elements"][element.value]["u_value_in_watt_per_m2_per_kelvin"] == envelope.u_value(element)

    def test_every_dutch_row_says_zero_thermal_bridging_and_gets_hisims_default(self, document: RefurbishmentVariants) -> None:
        """The NL rows state ``delta_U_ThermalBridging`` 0, for which the Building uses 0.1."""
        dutch = [variant for country, _, band in bands(document) if country == "NL" for variant in band["variants"].values()]
        irish = [variant for country, _, band in bands(document) if country == "IE" for variant in band["variants"].values()]

        assert len(dutch) == 72
        assert {variant["thermal_bridging_surcharge_origin"] for variant in dutch} == {"hisim_default_for_zero_row"}
        assert {variant["thermal_bridging_surcharge_in_watt_per_m2_per_kelvin"] for variant in dutch} == {0.1}
        assert {variant["thermal_bridging_surcharge_origin"] for variant in irish} == {"tabula_row"}

    def test_the_six_bands_without_002_fall_back_to_their_existing_state(self, document: RefurbishmentVariants) -> None:
        """T-FALL: IE SFH and AB band 10 and every NL band 06 carry ``fallback`` with the 001 values and no measures."""
        fallen = {f"{country}.N.{typology}.{band['band']}" for country, typology, band in bands(document) if band["variants"]["usual_refurb"]["fallback"]}

        assert fallen == {"IE.N.SFH.10", "IE.N.AB.10", "NL.N.SFH.06", "NL.N.TH.06", "NL.N.MFH.06", "NL.N.AB.06"}
        for country, typology, band in bands(document):
            usual, unrenovated = band["variants"]["usual_refurb"], band["variants"]["unrenovated"]
            if f"{country}.N.{typology}.{band['band']}" not in fallen:
                assert usual["tabula_variant"] == "002"
                continue
            assert usual["fallback"]["retrofit_status"] == "unrenovated"
            assert "has no variant 002 (usual_refurb)" in usual["fallback"]["note"]
            assert usual["fallback"]["note"].endswith(f"({', '.join(sorted(fallen))})"), "only bands a request can be placed in"
            assert usual["already_performed_measures"] == {}
            assert {key: value for key, value in usual.items() if key not in ("retrofit_status", "fallback")} == {
                key: value for key, value in unrenovated.items() if key not in ("retrofit_status", "fallback")
            }

    def test_an_unrenovated_variant_has_no_measures(self, document: RefurbishmentVariants) -> None:
        """The existing state is where every refurbishment starts; it stands for no occurrence."""
        for _, _, band in bands(document):
            unrenovated = band["variants"]["unrenovated"]
            assert unrenovated["already_performed_measures"] == {}
            assert all(element["measures"] == [] for element in unrenovated["elements"].values())

    def test_a_dutch_usual_refurbishment_door_carries_the_rows_unrefurbished_door_u_value(self, document: RefurbishmentVariants) -> None:
        """The NL 002 rows state a door area, no door measure and ``U_Actual_Door_1`` 0, so the door is the row's ``U_Door_1``.

        Bead hisim-component-physics-4g9.133: the ``Building`` used to simulate these doors at U 0. Band 06 has no
        variant 002 and falls back to the existing state, so it is not among them.
        """
        expected_u_values_by_typology_and_band = {
            (typology, band): 3.5 for typology in ("SFH", "TH", "MFH", "AB") for band in ("01", "02", "03", "04")
        }
        expected_u_values_by_typology_and_band.update({(typology, "05"): 1.65 for typology in ("SFH", "TH", "MFH", "AB")})
        expected_u_values_by_typology_and_band[("AB", "04")] = 2.0
        doors = {
            (typology, band["band"]): band["variants"]["usual_refurb"]["elements"]["door"]
            for country, typology, band in bands(document)
            if country == "NL" and band["band"] != "06"
        }

        assert {key: door["u_value_in_watt_per_m2_per_kelvin"] for key, door in doors.items()} == expected_u_values_by_typology_and_band
        for door in doors.values():
            assert door["measures"] == []
            assert door["u_value_origin"] == "TABULA row, U_Door_1, because U_Actual_Door_1 is 0 and the row states no door measure"

    def test_two_builds_are_byte_identical(self, document: RefurbishmentVariants) -> None:
        """Rule 2: a function of the image alone, with no timestamp."""
        assert RefurbishmentVariants.build().to_json() == document.to_json()

    def test_the_command_writes_the_document(self, document: RefurbishmentVariants, tmp_path: Path) -> None:
        """``python -m hisim.renovisor variants --out FILE`` writes what the build returns, and exits 0."""
        out = tmp_path / "refurbishment_variants.json"

        assert RenovisorCommandLine.main(["variants", "--out", str(out)]) == 0
        assert out.read_text(encoding="utf-8") == document.to_json()


@pytest.mark.base
class TestTheIrishDetachedHouseOf1967To1977:
    """``IE.N.SFH.05``, the mockup's house, its three variants read off the TABULA rows by hand."""

    @pytest.fixture(name="variants")
    def fixture_variants(self, document: RefurbishmentVariants) -> Dict[str, Any]:
        """The band's three variants."""
        return dict(band_of(document.body, "IE", "SFH", "05")["variants"])

    def test_the_air_gets_tighter_with_each_refurbishment(self, variants: Dict[str, Any]) -> None:
        """``n_air_infiltration`` 0.4, 0.2, 0.1 per hour."""
        assert [variants[status]["air_infiltration_rate_per_hour"] for status in ("unrenovated", "usual_refurb", "advanced_refurb")] == [0.4, 0.2, 0.1]

    def test_the_usual_refurbishment_is_a_loft_roll_a_bead_filled_cavity_and_pvc_double_glazing(self, variants: Dict[str, Any]) -> None:
        """+25 cm on the attic floor (R 6.25), 10 cm bead fill (R 2.56), PVC 2G low-E at U 2.0; floor and door untouched."""
        usual = variants["usual_refurb"]

        assert usual["already_performed_measures"] == {
            "rolled_out_attic_insulation": {"thickness_in_mm": 250, "declared_thermal_conductivity_in_w_per_m_k": 0.04},
            "cavity_wall_insulation": {"material": "eps_beads", "fill_extent_in_percent": 100, "declared_thermal_conductivity_in_w_per_m_k": 0.0391},
            "windows": {"glazing_panes": 2, "frame_material": "plastic", "low_emissivity_coating": True, "u_value_in_watt_per_m2_per_kelvin": 2.0},
        }
        assert usual["elements"]["roof"]["measures"][0]["tabula"]["measure_code"] == "IE.Roof.Insulation25cm.01"
        assert usual["elements"]["roof"]["measures"][0]["tabula"]["mapping_rule"] == "roof_type"
        assert usual["elements"]["facade"]["measures"][0]["tabula"]["insulation_thickness_in_mm"] == 100
        assert usual["elements"]["window"]["measures"][0]["tabula"]["g_value"] == 0.72
        assert usual["elements"]["floor"]["measures"] == []
        assert usual["elements"]["door"]["measures"] == []
        assert [usual["elements"][element]["u_value_in_watt_per_m2_per_kelvin"] for element in ("roof", "facade", "floor")] == [0.13, 0.32, 1.38]

    def test_the_advanced_refurbishment_clads_the_wall_with_the_codes_90_mm_and_fits_triple_glazing(self, variants: Dict[str, Any]) -> None:
        """Ext cladding 90 mm (the column says 0.10) at 0.09 / 4.35 = 0.0207 W/(m K); phenolic floor; PVC 3G low-E at U 1.3."""
        advanced = variants["advanced_refurb"]
        cladding = advanced["elements"]["facade"]["measures"][0]

        assert cladding["id"] == "external_insulation"
        assert cladding["options"] == {"thickness_in_mm": 90, "declared_thermal_conductivity_in_w_per_m_k": 0.0207}
        assert cladding["tabula"]["insulation_thickness_in_mm"] == 100
        assert cladding["tabula"]["thickness_origin"] == "mapping_file"
        assert advanced["already_performed_measures"]["windows"] == {
            "glazing_panes": 3,
            "frame_material": "plastic",
            "low_emissivity_coating": True,
            "u_value_in_watt_per_m2_per_kelvin": 1.3,
        }
        assert advanced["already_performed_measures"]["solid_ground_floor_insulation"] == {
            "material": "phenolic_rigid_board",
            "thickness_in_mm": 70,
            "declared_thermal_conductivity_in_w_per_m_k": 0.035,
        }
        assert advanced["already_performed_measures"]["rolled_out_attic_insulation"]["thickness_in_mm"] == 250


@pytest.mark.base
class TestTheOccurrences:
    """T-OCC, T-FLAT, T-SER, T-PAIR and the thickness rules of the owner's decisions."""

    def test_every_published_layer_added_to_the_unrenovated_part_gives_the_rows_u_value(self, document: RefurbishmentVariants) -> None:
        """T-SER: 1 / (1 / U_unrenovated + thickness / conductivity) is the row's U within 0.005, but on the phenolic floors.

        The layer checked is the published one, the pair a prefilled inventory states, so the U-only codes' derived
        layers are covered as well as the stated ones. The four 70 mm phenolic floors are the one divergence: a
        ``Replace`` of the whole floor, whose U-value TABULA fixes at 0.5.
        """
        entries = insulation_entries(document)
        diverging = set()

        for _, entry in entries:
            tabula = entry["tabula"]
            series = 1 / (1 / tabula["u_value_unrenovated_in_watt_per_m2_per_kelvin"] + layer_resistance(entry))
            if series != pytest.approx(tabula["u_value_in_watt_per_m2_per_kelvin"], abs=0.005):
                diverging.add((tabula["measure_code"], tabula["measure_type"]))

        assert diverging == {("IE.Floor.70mm rigid phenolic board.01", "Replace")}
        assert sum(entry["tabula"]["measure_code"] == "IE.Floor.70mm rigid phenolic board.01" for _, entry in entries) == 4

    def test_the_replace_entries_are_the_phenolic_floors_and_the_u_only_codes(self, document: RefurbishmentVariants) -> None:
        """270 insulation entries, 11 of them ``Replace``: the four phenolic floors and the seven U-only parts that get a layer."""
        entries = insulation_entries(document)
        replaced = [entry["tabula"] for _, entry in entries if entry["tabula"]["measure_type"] == "Replace"]

        assert len(entries) == 270
        assert len(replaced) == 11
        assert {tabula["thickness_origin"] for tabula in replaced if tabula["measure_code"] != "IE.Floor.70mm rigid phenolic board.01"} == {
            "derived_from_resistance"
        }

    def test_every_thickness_and_conductivity_pair_reproduces_the_resistance_the_layer_adds(self, document: RefurbishmentVariants) -> None:
        """T-PAIR: thickness / 1000 / conductivity is the resistance the layer adds within 0.015 m2K/W, whatever the thickness's origin.

        That resistance is the row's ``R`` where the row states a thickness, and 1/U_row - 1/U_unrenovated for a U-only
        code, whose ``R`` is 1/U of the whole renovated part (``tabula.added_thermal_resistance_in_m2_k_per_w`` keeps it).
        """
        for _, entry in insulation_entries(document):
            tabula = entry["tabula"]
            if tabula["thickness_origin"] == "derived_from_resistance":
                added = 1 / tabula["u_value_in_watt_per_m2_per_kelvin"] - 1 / tabula["u_value_unrenovated_in_watt_per_m2_per_kelvin"]
                assert tabula["added_thermal_resistance_in_m2_k_per_w"] == pytest.approx(1 / tabula["u_value_in_watt_per_m2_per_kelvin"], abs=0.01)
            else:
                added = tabula["added_thermal_resistance_in_m2_k_per_w"]
            assert layer_resistance(entry) == pytest.approx(added, abs=0.015), tabula["measure_code"]

    def test_the_u_only_codes_derive_the_layer_that_reaches_the_rows_u_value(self, document: RefurbishmentVariants) -> None:
        """(1/U_row - 1/U_001) x 0.035 x 1000 rounded: 50, 28, 131, 83 and 28 mm; the row's 0 and ``R`` stay in ``tabula``."""
        derived = {
            (code, entry["tabula"]["sub_element"]): (
                entry["tabula"]["measure_code"],
                entry["options"]["thickness_in_mm"],
                entry["options"]["declared_thermal_conductivity_in_w_per_m_k"],
                entry["tabula"]["insulation_thickness_in_mm"],
                entry["tabula"]["added_thermal_resistance_in_m2_k_per_w"],
            )
            for code, entry in insulation_entries(document)
            if entry["tabula"]["thickness_origin"] == "derived_from_resistance"
        }

        assert derived == {
            ("IE.N.SFH.10.Gen.ReEx.001.003", "Roof_1"): ("IE.Roof.Roof U=0.13.00", 50, 0.035, 0, 7.69),
            ("IE.N.SFH.10.Gen.ReEx.001.003", "Wall_1"): ("IE.Wall.Wall U = 0.18.01", 28, 0.035, 0, 5.56),
            ("IE.N.AB.10.Gen.ReEx.001.003", "Roof_1"): ("IE.Roof.Roof U=0.10.00", 131, 0.035, 0, 10.0),
            ("IE.N.AB.10.Gen.ReEx.001.003", "Roof_2"): ("IE.Roof.Roof U=0.10.00", 131, 0.035, 0, 10.0),
            ("IE.N.AB.10.Gen.ReEx.001.003", "Wall_1"): ("IE.Wall.Wall U = 0.14.01", 83, 0.035, 0, 7.14),
            ("IE.N.AB.10.Gen.ReEx.001.003", "Wall_2"): ("IE.Wall.Wall U = 0.14.01", 83, 0.035, 0, 7.14),
            ("IE.N.AB.10.Gen.ReEx.001.003", "Floor_1"): ("IE.Floor.Floor U=0.14.01", 28, 0.035, 0, 3.57),
        }

    def test_the_u_only_floor_whose_row_keeps_the_existing_u_value_gets_no_occurrence(self, document: RefurbishmentVariants) -> None:
        """``IE.N.SFH.10`` ``003``: the floor's code says U=0.15, but the row keeps the existing 0.30, so no layer is published."""
        rows = TabulaIndex.rows_by_code()
        advanced_row, unrenovated_row = rows["IE.N.SFH.10.Gen.ReEx.001.003"], rows["IE.N.SFH.10.Gen.ReEx.001.001"]
        advanced = band_of(document.body, "IE", "SFH", "10")["variants"]["advanced_refurb"]

        assert advanced_row["Code_Measure_Floor_1"] == "IE.Floor.Floor U=0.15.01"
        assert TabulaCell.decimal(advanced_row, "U_Actual_Floor_1") == TabulaCell.decimal(unrenovated_row, "U_Actual_Floor_1") == Decimal("0.30")
        assert advanced["elements"]["floor"]["measures"] == []
        assert "solid_ground_floor_insulation" not in advanced["already_performed_measures"]
        assert [entry["tabula"]["sub_element"] for element in ("roof", "facade") for entry in advanced["elements"][element]["measures"]] == ["Roof_1", "Wall_1"]

    def test_the_four_codes_whose_figure_the_column_rounds_away_state_their_own(self, document: RefurbishmentVariants) -> None:
        """77.5 -> 78, 82.5 -> 83, 90 and 75 mm from the mapping file, conductivity from that figure; the column's 80, 80, 100, 80 kept."""
        stated = {
            entry["tabula"]["measure_code"]: (entry["options"]["thickness_in_mm"], entry["options"]["declared_thermal_conductivity_in_w_per_m_k"],
                                              entry["tabula"]["insulation_thickness_in_mm"])
            for _, entry in insulation_entries(document)
            if entry["tabula"]["thickness_origin"] == "mapping_file"
        }

        assert stated == {
            "IE.Wall.77.5 mm Drylining .01": (78, 0.0248, 80),
            "IE.Wall.82.5 mm Drylining .01": (83, 0.0247, 80),
            "IE.Wall.Ext cladding 90 mm .01": (90, 0.0207, 100),
            "IE.Roof.Insulation rafter upgrade (75mm insulation) + plasterboard.01": (75, 0.0314, 80),
        }

    def test_dutch_walls_are_external_and_dutch_floors_follow_the_cellar(self, document: RefurbishmentVariants) -> None:
        """NL walls -> external_insulation; AB and MFH (cellar N) -> basement ceiling, SFH and TH (no cellar) -> solid ground floor."""
        found: Dict[Tuple[str, str], set] = {}
        for country, typology, band in bands(document):
            if country != "NL":
                continue
            for variant in band["variants"].values():
                for element in ("facade", "floor"):
                    found.setdefault((typology, element), set()).update(entry["id"] for entry in variant["elements"][element]["measures"])

        assert {found[(typology, "facade")] == {"external_insulation"} for typology in ("SFH", "TH", "MFH", "AB")} == {True}
        assert found[("AB", "floor")] == found[("MFH", "floor")] == {"basement_ceiling_insulation"}
        assert found[("SFH", "floor")] == found[("TH", "floor")] == {"solid_ground_floor_insulation"}

    def test_dutch_windows_take_panes_and_coating_from_the_u_value(self, document: RefurbishmentVariants) -> None:
        """NL.Window.Ins.01 (U 1.8) is double low-E, Ins.02 (U 1.0) triple low-E; no frame named."""
        windows = {entry["tabula"]["measure_code"]: entry["options"] for _, entry in measure_entries(document) if entry["tabula"]["measure_code"].startswith("NL.Window")}

        assert windows == {
            "NL.Window.Ins.01": {"glazing_panes": 2, "low_emissivity_coating": True, "u_value_in_watt_per_m2_per_kelvin": 1.8},
            "NL.Window.Ins.02": {"glazing_panes": 3, "low_emissivity_coating": True, "u_value_in_watt_per_m2_per_kelvin": 1.0},
        }

    def test_the_flat_object_takes_each_measure_from_its_largest_part(self, document: RefurbishmentVariants) -> None:
        """T-FLAT, derived here independently: per measure id, the occurrence of the part with the largest area, first on a tie.

        92 refurbished variants are not fallbacks; 90 of them carry measures, because TABULA records no work at all on
        ``IE.N.AB.09``'s 002 and 003 rows (built 2005-2010, they equal the existing state).
        """
        checked = 0
        for _, _, band in bands(document):
            for variant in band["variants"].values():
                expected: Dict[str, Any] = {}
                largest: Dict[str, float] = {}
                for element in ("roof", "facade", "floor", "window", "door"):
                    for entry in variant["elements"][element]["measures"]:
                        if largest.get(entry["id"], -1.0) < entry["tabula"]["area_in_m2"]:
                            expected[entry["id"]], largest[entry["id"]] = entry["options"], entry["tabula"]["area_in_m2"]
                assert variant["already_performed_measures"] == expected
                checked += bool(expected)

        assert checked == 90

    def test_the_two_wall_parts_of_ie_sfh_04_give_the_larger_ones_occurrence(self, document: RefurbishmentVariants) -> None:
        """``IE.N.SFH.04`` usual: Wall_1 100 mm EPS and Wall_2 70 mm cladding, both external; the key is Wall_1's."""
        usual = band_of(document.body, "IE", "SFH", "04")["variants"]["usual_refurb"]
        walls = usual["elements"]["facade"]["measures"]

        assert [(entry["id"], entry["tabula"]["sub_element"]) for entry in walls] == [("external_insulation", "Wall_1"), ("external_insulation", "Wall_2")]
        assert usual["already_performed_measures"]["external_insulation"] == walls[0]["options"]
        assert walls[0]["options"]["material"] == "eps_rigid_board"

    def test_an_occurrence_the_contracts_schema_refuses_fails_the_build(self) -> None:
        """T-OCC: the occurrences are validated against the expanded inventory schema; a window with four panes is refused."""
        RefurbishmentVariants.validate_occurrences("X", {"windows": {"glazing_panes": 3}})
        with pytest.raises(VariantsError, match="X: the contract's inventory schema refuses"):
            RefurbishmentVariants.validate_occurrences("X", {"windows": {"glazing_panes": 4}})


@pytest.mark.base
class TestSpain:
    """The document's Spanish part, built as if Spain were accepted already."""

    @pytest.fixture(name="spanish", scope="class")
    def fixture_spanish(self) -> Iterator[RefurbishmentVariants]:
        """The document with Spain accepted; its build validates it against the schema and the contract."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(SemanticChecks, "NOT_SERVED_YET", {})
            yield RefurbishmentVariants.build()

    def test_it_lists_the_24_houses_and_says_that_they_are_mediterranean(self, spanish: RefurbishmentVariants) -> None:
        """The other countries carry no such note."""
        countries = {country["country_code"]: country for country in spanish.body["countries"]}

        assert list(countries) == ["ES", "IE", "NL"]
        assert not spanish.body["unsupported_countries"]
        assert "Mediterranean" in countries["ES"]["note"]
        assert "note" not in countries["IE"] and "note" not in countries["NL"]
        assert len([band for country, _, band in bands(spanish) if country == "ES"]) == 24

    def test_every_layer_gives_the_corrected_u_value(self, spanish: RefurbishmentVariants) -> None:
        """T-SER for Spain; 0.006 because the corrected roof U-values have two decimals only."""
        entries = [entry for code, entry in insulation_entries(spanish) if code.startswith("ES.")]

        assert len(entries) > 80
        for entry in entries:
            tabula = entry["tabula"]
            series = 1 / (1 / tabula["u_value_unrenovated_in_watt_per_m2_per_kelvin"] + layer_resistance(entry))
            assert series == pytest.approx(tabula["u_value_in_watt_per_m2_per_kelvin"], abs=0.006), tabula["measure_code"]

    def test_a_house_of_1960_to_1979(self, spanish: RefurbishmentVariants) -> None:
        """Usual: 20 mm on the roof, a filled cavity, new windows; advanced: 60 mm, 50 mm outside, the same windows; the floor stays."""
        variants = band_of(spanish.body, "ES", "SFH", "04")["variants"]
        usual, advanced = (variants[status]["already_performed_measures"] for status in ("usual_refurb", "advanced_refurb"))

        assert set(usual) == {"rafter_insulation", "cavity_wall_insulation", "windows"}
        assert set(advanced) == {"rafter_insulation", "external_insulation", "windows"}
        assert (usual["rafter_insulation"]["thickness_in_mm"], advanced["rafter_insulation"]["thickness_in_mm"]) == (20, 60)
        assert usual["windows"] == advanced["windows"]
        assert len(variants["advanced_refurb"]["tabula_row_notes"]) == 2
        assert "tabula_row_notes" not in variants["unrenovated"]

    def test_each_refurbishment_lowers_every_u_value_or_keeps_it(self, spanish: RefurbishmentVariants) -> None:
        """No element of a Spanish house gets worse from one state to the next, with one small exception of the table.

        The facade of ``MFH.05`` goes from 0.305 (50 mm inside, usual) to 0.317 (100 mm outside, advanced), because the
        table gives the thicker layer the lower resistance. HiSim does not correct it.
        """
        worse = []
        for country, _, band in bands(spanish):
            if country != "ES":
                continue
            states = [band["variants"][status]["elements"] for status in ("unrenovated", "usual_refurb", "advanced_refurb")]
            for element in states[0]:
                built, usual, advanced = (state[element]["u_value_in_watt_per_m2_per_kelvin"] for state in states)
                if not built >= usual >= advanced:
                    worse.append((band["tabula_code_stem"], element, usual, advanced))

        assert worse == [("ES.ME.MFH.05.Gen.ReEx.001", "facade", 0.305, 0.317)]

    def test_a_confirmed_zero_surcharge_is_the_rows_own(self, spanish: RefurbishmentVariants) -> None:
        """The newest Spanish houses have 0 from the table; a Dutch 0 is still HiSim's 0.1."""
        spanish_house = band_of(spanish.body, "ES", "SFH", "06")["variants"]["unrenovated"]
        dutch_house = band_of(spanish.body, "NL", "SFH", "05")["variants"]["unrenovated"]

        assert (
            spanish_house["thermal_bridging_surcharge_in_watt_per_m2_per_kelvin"], spanish_house["thermal_bridging_surcharge_origin"]
        ) == (0.0, "tabula_row")
        assert dutch_house["thermal_bridging_surcharge_origin"] == "hisim_default_for_zero_row"


@pytest.mark.base
class TestTheRules:
    """The small rules the occurrences are built from, each checked directly."""

    @pytest.mark.parametrize("u_value, panes", [("0.7", 3), ("1.0", 3), ("1.2", 2), ("3.0", 2), ("3.1", 1)])
    def test_the_pane_rule_by_u_value(self, u_value: str, panes: int) -> None:
        """At most 1.0 triple, at most 3.0 double, else single (owner, 2026-12-05)."""
        assert Occurrences.glazing_panes(Decimal(u_value)) == panes

    @pytest.mark.parametrize(
        "code, u_value",
        [("IE.Roof.Roof U=0.10.00", 0.1), ("IE.Wall.Wall U = 0.14.01", 0.14), ("IE.Window.Window U=0.7.01", 0.7), ("IE.Roof.Insulation25cm.01", None)],
    )
    def test_the_target_u_value_is_read_off_the_codes_words(self, code: str, u_value: Any) -> None:
        """The trailing ``.00``/``.01`` of the code is not part of the figure."""
        assert Occurrences.target_u_value(code) == u_value

    def test_rounding_is_half_up_on_the_decimal_figure(self) -> None:
        """0.125 to two places is 0.13, where ``round(0.125, 2)`` gives 0.12 by rounding half to even."""
        assert round(0.125, 2) == 0.12
        assert Occurrences.rounded_half_up(Decimal("0.125"), Decimal("0.01")) == Decimal("0.13")
        assert Occurrences.rounded_half_up(Decimal("0.10") / Decimal("2.56"), Decimal("0.0001")) == Decimal("0.0391")
        assert Occurrences.rounded_half_up(Decimal("3.57") * Decimal("35"), Decimal(1)) == Decimal(125)

    @pytest.mark.parametrize(
        "u_value, u_value_unrenovated, thickness_in_mm",
        [("0.13", "0.16", 50), ("0.18", "0.21", 28), ("0.10", "0.16", 131), ("0.14", "0.21", 83), ("0.28", "0.36", 28)],
    )
    def test_a_u_only_layer_adds_the_resistance_between_the_two_u_values(self, u_value: str, u_value_unrenovated: str, thickness_in_mm: int) -> None:
        """(1/U_row - 1/U_unrenovated) x 0.035 x 1000, rounded half up: the five figures of the U-only Irish parts."""
        assert Occurrences.derived_thickness_in_mm(Decimal(u_value), Decimal(u_value_unrenovated)) == thickness_in_mm

    def test_no_layer_reaches_a_u_value_that_is_not_below_the_unrenovated_one(self) -> None:
        """A row that keeps or worsens the unrenovated U-value has no added layer; deriving one fails loudly."""
        with pytest.raises(VariantsError, match="is not below the unrenovated 0.30"):
            Occurrences.derived_thickness_in_mm(Decimal("0.30"), Decimal("0.30"))

    def test_only_a_u_only_part_that_keeps_its_unrenovated_u_value_is_left_unchanged(self) -> None:
        """The skip applies to a ``derive_thickness`` code whose row keeps the ``001`` value, and to nothing else."""
        figures = SubElementFigures(
            sub_element=SubElement.FLOOR_1,
            measure_code="IE.Floor.Floor U=0.15.01",
            measure_type="Replace",
            area_in_m2=Decimal("80"),
            insulation_thickness_in_m=Decimal("0"),
            added_thermal_resistance_in_m2_k_per_w=Decimal("3.33"),
            u_value_in_watt_per_m2_per_kelvin=Decimal("0.30"),
            g_value=None,
        )
        u_only = TabulaMeasureEntry(code="IE.Floor.Floor U=0.15.01", measure="by_cellar_condition", derive_thickness=True)

        assert Occurrences.leaves_part_unchanged(u_only, figures, Decimal("0.30"))
        assert not Occurrences.leaves_part_unchanged(u_only, figures, Decimal("0.36"))
        assert not Occurrences.leaves_part_unchanged(dataclasses.replace(u_only, derive_thickness=False), figures, Decimal("0.30"))

    def test_a_cell_is_read_with_its_decimal_comma_and_an_empty_one_is_refused(self) -> None:
        """The processed table writes ``0,320``; an empty cell is a broken row, not a zero."""
        assert TabulaCell.decimal({"U": "0,320"}, "U") == Decimal("0.320")
        with pytest.raises(VariantsError, match="no value in U"):
            TabulaCell.decimal({"U": " "}, "U")
        with pytest.raises(VariantsError, match="'n/a', not a number"):
            TabulaCell.decimal({"U": "n/a"}, "U")

    def test_each_sub_element_belongs_to_its_element(self) -> None:
        """A Wall part is the facade; windows and doors are the openings."""
        assert [sub_element.element for sub_element in (SubElement.ROOF_2, SubElement.WALL_3, SubElement.FLOOR_1)] == [
            ThermalElement.ROOF,
            ThermalElement.FACADE,
            ThermalElement.FLOOR,
        ]
        assert [sub_element for sub_element in SubElement if sub_element.is_opening] == [SubElement.WINDOW_1, SubElement.WINDOW_2, SubElement.DOOR_1]

    def test_the_unsupported_country_sentence_names_the_country(self) -> None:
        """The request's refusal and the document's entry share it."""
        assert SemanticChecks.unsupported_country_message("ES") == (
            "a dwelling in 'ES' cannot be calculated yet: HiSim does not simulate closed shutters and air conditioning in a Spanish summer yet"
        )
        assert SemanticChecks.unsupported_country_message("DE").startswith("'DE' has no TABULA '.N.' building typology")


@pytest.mark.base
class TestTheWorkedExample:
    """The example of the interface bundle validates and is what the generator writes for its two bands."""

    def test_the_example_validates_against_the_schema(self) -> None:
        """Acceptance: the example beside the spec validates."""
        Draft202012Validator(InterfaceFiles.variants_schema()).validate(InterfaceFiles.variants_example())

    def test_the_examples_bands_and_refusals_are_the_generators(self, document: RefurbishmentVariants) -> None:
        """``IE.N.SFH.05`` and ``NL.N.SFH.06`` (with its fallback), the ES entry and the translator block equal the generated ones.

        The translator block is compared whole but for its two commits, which the example writes as placeholders, so
        the next step of the translator version fails here instead of drifting; the top-level ``engine_version`` is a
        placeholder too.
        """
        example = InterfaceFiles.variants_example()
        body = copy.deepcopy(document.body)
        placeholders = ("commit", "hisim_commit")

        for country, typology, number in (("IE", "SFH", "05"), ("NL", "SFH", "06")):
            assert json.dumps(band_of(example, country, typology, number), sort_keys=True) == json.dumps(band_of(body, country, typology, number), sort_keys=True)
        assert example["unsupported_countries"] == body["unsupported_countries"]
        assert {key: value for key, value in example["translator"].items() if key not in placeholders} == {
            key: value for key, value in body["translator"].items() if key not in placeholders
        }
        assert set(example["translator"]) == set(body["translator"])
