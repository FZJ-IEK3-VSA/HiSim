"""T-TABULA: which archetype a dwelling is simulated as, and what that approximated.

Three rules. The typology is the inventory's ``tabula_building_type``, taken verbatim; the age band
is the one whose year range contains the construction year, clamped at both ends; the variant is the
one ``building_config.general.retrofit_status`` selects (``001`` when absent, ``001`` with a note where the band lacks it). Every generic-example
row is selectable: the ``Building`` component guards a zero door or window area and gives a row
without a door area TABULA's estimated door (hisim-component-physics-4g9.1), so the former usable-row workaround --
a row without door or window geometry was skipped for the nearest band that had one -- is gone.

``IE.N.SFH.05`` (1967-1977), the row the workaround used to skip for the mockup's 1975 house, is
the example the specification names on both sides.
"""

from typing import Optional

import pytest

from hisim.renovisor.request import SemanticChecks
from hisim.renovisor.tabula import AgeBand, ArchetypeEnvelope, BuildingCode, BuildingCodeSelector, TabulaIndex, TabulaUnresolvable
from hisim.renovisor.vocabulary import Country, RetrofitStatus, TabulaBuildingType, ThermalElement
from hisim.renovisor.weather_regions import WeatherRegions


def select(
    tabula_building_type: TabulaBuildingType,
    year: int,
    country: str = "IE",
    retrofit_status: Optional[RetrofitStatus] = None,
) -> BuildingCode:
    """Return the selection for one dwelling, with the arguments named for readability."""
    return BuildingCodeSelector.select(
        country=country,
        tabula_building_type=tabula_building_type,
        construction_year=year,
        retrofit_status=retrofit_status,
    )


@pytest.mark.base
class TestTheIndex:
    """What the processed TABULA table carries, read as HiSim's own reader reads it."""

    def test_every_country_with_a_generic_typology_is_indexed(self) -> None:
        """Seventeen countries carry ``.N.`` codes, Ireland and the Netherlands among them; Spain comes with its ``.ME.`` ones."""
        countries = TabulaIndex.countries()
        assert len(countries) == 18
        assert {"IE", "NL", "DE", "ES"} <= countries

    def test_spain_has_its_mediterranean_houses(self) -> None:
        """Four typologies of six bands, each in all three states; other regional codes (``DE.East``, ``AT.MT``) stay out."""
        spanish = {code for code in TabulaIndex.codes() if code.startswith("ES.")}

        assert TabulaIndex.typologies("ES") == {"SFH", "TH", "MFH", "AB"}
        assert spanish == {
            f"ES.ME.{typology}.0{band}.Gen.ReEx.001.00{variant}"
            for typology in ("SFH", "TH", "MFH", "AB") for band in range(1, 7) for variant in (1, 2, 3)
        }
        assert not [code for code in TabulaIndex.codes() if code.split(".")[1] != ("ME" if code.startswith("ES.") else "N")]

    def test_a_code_is_put_together_with_the_countrys_region(self) -> None:
        """``N`` for a whole country, ``ME`` for Spain."""
        assert TabulaIndex.stem("ES", "SFH") == "ES.ME.SFH"
        assert TabulaIndex.stem("IE", "SFH", "05") == "IE.N.SFH.05"
        assert TabulaIndex.code("ES", "AB", "01", "003") == "ES.ME.AB.01.Gen.ReEx.001.003"

    def test_a_corrected_row_is_read_corrected(self) -> None:
        """The index and the ``Building`` read the same U-value: 0.46 for a roof the table leaves at 4.17."""
        code = "ES.ME.SFH.04.Gen.ReEx.001.003"

        assert TabulaIndex.rows_by_code()[code]["U_Actual_Roof_1"] == "0,46"
        assert ArchetypeEnvelope.of(code, 100.0).u_value(ThermalElement.ROOF) == pytest.approx(0.46)

    def test_ireland_carries_three_of_the_four_typologies_the_inventory_can_name(self) -> None:
        """SFH, TH and AB; Ireland has no generic MFH rows."""
        assert TabulaIndex.typologies("IE") >= {"SFH", "TH", "AB"}

    def test_a_row_is_read_by_its_code_with_every_column_as_the_table_spells_it(self) -> None:
        """The usual refurbishment of the mockup's band fills the cavity with 10 cm of beads; U 0.32 with a decimal comma."""
        row = TabulaIndex.rows_by_code()["IE.N.SFH.05.Gen.ReEx.001.002"]

        assert row["Code_Measure_Wall_1"] == "IE.Wall.Fill Bead10cm.01"
        assert row["U_Actual_Wall_1"] == "0,320"
        assert set(TabulaIndex.rows_by_code()) == TabulaIndex.codes()
        with pytest.raises(TypeError):
            row["U_Actual_Wall_1"] = "0,1"  # type: ignore[index]

    def test_every_simulable_country_has_a_reviewed_design_temperature(self) -> None:
        """Every country a request can name carries a reviewed design temperature.

        TABULA cannot supply the design condition -- its ``Theta_e_Base`` is the 12 °C degree-day
        base -- so without that constant the weather cannot be built.
        """
        for country in TabulaIndex.countries() & {"IE", "NL", "ES"}:
            assert country in WeatherRegions.countries_with_weather(), country


@pytest.mark.base
class TestTheTypology:
    """The inventory names the typology itself, so the selection takes it verbatim."""

    @pytest.mark.parametrize("typology", [TabulaBuildingType.SFH, TabulaBuildingType.TH, TabulaBuildingType.AB])
    def test_the_stated_typology_is_the_codes_typology_with_no_note(self, typology: TabulaBuildingType) -> None:
        """No mapping and no approximation: ``SFH`` is ``IE.N.SFH.…``."""
        selection = select(typology, 1990)

        assert selection.typology == typology.value
        assert selection.code.startswith(f"IE.N.{typology.value}.")
        assert not selection.is_approximated()

    def test_a_typology_the_country_has_no_rows_of_is_refused(self) -> None:
        """Ireland has no MFH rows, which the request validation turns into ``tabula.unresolvable``."""
        with pytest.raises(TabulaUnresolvable, match="IE.N.MFH"):
            select(TabulaBuildingType.MFH, 1990)


@pytest.mark.base
class TestTheBand:
    """The band containing the construction year, clamped at both ends."""

    @pytest.mark.parametrize(
        "year, band",
        [(1900, "02"), (1929, "02"), (1930, "03"), (1949, "03"), (1950, "04"), (1966, "04")],
    )
    def test_the_boundaries_of_the_irish_single_family_bands(self, year: int, band: str) -> None:
        """A year on a boundary belongs to the band whose range contains it, not to its neighbour."""
        assert select(TabulaBuildingType.SFH, year).code == f"IE.N.SFH.{band}.Gen.ReEx.001.001"

    @pytest.mark.parametrize("year, band", [(1950, "04"), (1978, "06"), (1983, "07")])
    def test_the_german_single_family_bands_are_indexed_too(self, year: int, band: str) -> None:
        """The index is not Irish: every ``.N.`` country resolves the same way."""
        code = select(TabulaBuildingType.SFH, year, country="DE").code
        assert code.startswith(f"DE.N.SFH.{band}.")

    def test_a_year_before_every_band_is_clamped_with_a_note(self) -> None:
        """Outside the covered range the nearest band is used, and the note says which."""
        selection = select(TabulaBuildingType.AB, 1700)

        assert selection.is_approximated()
        assert any("nearest band" in note for note in selection.notes)

    def test_without_a_retrofit_status_the_variant_is_the_existing_state(self) -> None:
        """Absent, ``retrofit_status`` is ``unrenovated``: variant ``001``."""
        assert select(TabulaBuildingType.SFH, 1990).code.endswith(".Gen.ReEx.001.001")


@pytest.mark.base
class TestTheVariant:
    """``building_config.general.retrofit_status`` selects the TABULA variant, the code's last three digits (§5.3 step 3)."""

    @pytest.mark.parametrize(
        "status, variant",
        [
            (RetrofitStatus.UNRENOVATED, "001"),
            (RetrofitStatus.USUAL_REFURB, "002"),
            (RetrofitStatus.ADVANCED_REFURB, "003"),
        ],
    )
    def test_each_status_selects_its_variant(self, status: RetrofitStatus, variant: str) -> None:
        """The mockup's band carries all three variants, so each is used exactly, with no note."""
        selection = select(TabulaBuildingType.SFH, 1975, retrofit_status=status)

        assert selection.code == f"IE.N.SFH.05.Gen.ReEx.001.{variant}"
        assert selection.variant == variant
        assert selection.retrofit_status is status
        assert selection.variant_note is None

    def test_every_variant_of_a_band_is_indexed(self) -> None:
        """The index knows which variants a band has, not only its ``001``."""
        bands = {band.band: band for band in TabulaIndex.bands()[("IE", "SFH")]}

        assert {"001", "002", "003"} <= bands["05"].variants
        assert "002" not in bands["10"].variants
        assert "003" in bands["10"].variants

    @pytest.mark.parametrize(
        "country, tabula_building_type", [("IE", TabulaBuildingType.SFH), ("NL", TabulaBuildingType.TH)]
    )
    def test_a_band_without_the_wanted_variant_takes_the_existing_state_with_a_note(
        self, country: str, tabula_building_type: TabulaBuildingType
    ) -> None:
        """IE SFH band 10 and NL TH band 06 have no ``002``: ``001`` stands in, and the note names the gap."""
        selection = select(tabula_building_type, 2015, country=country, retrofit_status=RetrofitStatus.USUAL_REFURB)

        assert selection.code.endswith(".Gen.ReEx.001.001")
        assert selection.variant_note is not None
        assert "no variant 002 (usual_refurb)" in selection.variant_note
        assert not selection.is_approximated(), "the band and the typology were not approximated"

    def test_the_bands_without_the_usual_refurbishment_are_ie_10_nl_06_and_be_05(self) -> None:
        """The capability document announces ``usual_refurb`` approximated because of exactly these bands."""
        expected = (
            "BE.N.AB.05", "BE.N.MFH.05", "BE.N.SFH.05", "BE.N.TH.05",
            "IE.N.AB.10", "IE.N.SFH.10",
            "NL.N.AB.06", "NL.N.MFH.06", "NL.N.SFH.06", "NL.N.TH.06",
        )

        assert TabulaIndex.bands_without("002", ("BE", "IE", "NL")) == expected
        assert not TabulaIndex.bands_without("001", ("BE", "IE", "NL"))

    def test_the_fallback_note_names_only_bands_of_countries_a_request_may_name(self) -> None:
        """The note lists the six Irish and Dutch bands without ``002``, not the Belgian ones no request reaches."""
        expected = ("IE.N.AB.10", "IE.N.SFH.10", "NL.N.AB.06", "NL.N.MFH.06", "NL.N.SFH.06", "NL.N.TH.06")

        assert TabulaIndex.bands_without("002", SemanticChecks.accepted_countries()) == expected
        note = select(TabulaBuildingType.SFH, 2015, retrofit_status=RetrofitStatus.USUAL_REFURB).variant_note
        assert note is not None and note.endswith(f"({', '.join(expected)})")
        assert "BE." not in note

    def test_a_known_band_selects_its_variant_as_the_year_would(self) -> None:
        """``in_band`` is ``select`` without the year: band 10 has no ``002`` and falls back with the same note."""
        band = {band.band: band for band in TabulaIndex.bands()[("IE", "SFH")]}["10"]

        selection = BuildingCodeSelector.in_band("IE", "SFH", band, RetrofitStatus.USUAL_REFURB)

        assert selection == select(TabulaBuildingType.SFH, 2015, retrofit_status=RetrofitStatus.USUAL_REFURB)
        assert selection.code == "IE.N.SFH.10.Gen.ReEx.001.001"
        assert not selection.notes

    def test_an_advanced_refurbishment_of_the_newest_band_has_its_own_variant(self) -> None:
        """``003`` is present wherever ``002`` is, and in the newest Irish band without it."""
        selection = select(TabulaBuildingType.SFH, 2015, retrofit_status=RetrofitStatus.ADVANCED_REFURB)

        assert selection.code == "IE.N.SFH.10.Gen.ReEx.001.003"
        assert selection.variant_note is None


@pytest.mark.base
class TestTheTypesKeepTheirWord:
    """What a docstring promises about a value, the type enforces."""

    def test_a_band_without_its_existing_state_is_refused(self) -> None:
        """A band is indexed through its ``001`` row, so an ``AgeBand`` cannot lack it."""
        with pytest.raises(ValueError, match="001"):
            AgeBand(band="05", year_start=1967, year_end=1977, variants=frozenset({"002", "003"}))

    def test_a_codes_variant_is_its_last_three_digits(self) -> None:
        """``BuildingCode`` has one source for the variant: the code."""
        code = BuildingCode(code="IE.N.SFH.05.Gen.ReEx.001.003", typology="SFH", notes=())

        assert code.variant == "003"
        assert code.retrofit_status is RetrofitStatus.ADVANCED_REFURB


@pytest.mark.base
class TestTheArchetypeEnvelope:
    """What the ``Building`` makes of a row, asked of the ``Building`` itself.

    ``IE.N.SFH.05`` (1967-77) in its three variants: wall U 1.78 / 0.32 / 0.204 W/(m2K), air
    infiltration 0.4 / 0.2 / 0.1 1/h and thermal-bridge surcharge 0.15 / 0.15 / 0.10 W/(m2K).
    """

    @pytest.mark.parametrize(
        "variant, wall, infiltration, bridging",
        [("001", 1.78, 0.4, 0.15), ("002", 0.32, 0.2, 0.15), ("003", 0.204, 0.1, 0.1)],
    )
    def test_the_row_of_each_variant(self, variant: str, wall: float, infiltration: float, bridging: float) -> None:
        """The values the translator reports are the row's, as the Building reads it."""
        envelope = ArchetypeEnvelope.of(f"IE.N.SFH.05.Gen.ReEx.001.{variant}", 140)

        assert envelope.u_value(ThermalElement.FACADE) == pytest.approx(wall)
        assert envelope.air_infiltration_rate_per_hour == pytest.approx(infiltration)
        assert envelope.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin == pytest.approx(bridging)

    def test_the_u_values_fall_from_unrenovated_to_advanced(self) -> None:
        """No element gets worse with the refurbishment, and the walls, roof and windows get better."""
        envelopes = [
            ArchetypeEnvelope.of(f"IE.N.SFH.05.Gen.ReEx.001.{variant}", 140) for variant in ("001", "002", "003")
        ]

        for element in ThermalElement:
            values = [envelope.u_value(element) for envelope in envelopes]
            assert values == sorted(values, reverse=True), element
        for element in (ThermalElement.FACADE, ThermalElement.ROOF, ThermalElement.WINDOW):
            assert envelopes[0].u_value(element) > envelopes[2].u_value(element)

    def test_a_row_without_a_door_u_value_reports_the_estimated_door(self) -> None:
        """``IE.N.SFH.05`` states a door U-value of 0 in every variant; the Building estimates one."""
        for variant in ("001", "002", "003"):
            door = ArchetypeEnvelope.of(f"IE.N.SFH.05.Gen.ReEx.001.{variant}", 140).elements[ThermalElement.DOOR]

            assert door.u_value_in_watt_per_m2_per_kelvin > 0
            assert "mean U_Actual_Door_1" in door.origin
            assert f"variant {variant}" in door.origin
            assert not door.adjustment_factor_from_row

    def test_the_estimated_door_of_the_mockups_row_is_the_irish_national_mean(self) -> None:
        """With no door area stated, IE.N.SFH.05's 001 door is the mean of Ireland's national 001 doors."""
        door = ArchetypeEnvelope.of("IE.N.SFH.05.Gen.ReEx.001.001", 140).elements[ThermalElement.DOOR]

        assert door.u_value_in_watt_per_m2_per_kelvin == pytest.approx(2.872571428571429, abs=1e-12)
        assert door.origin.startswith("mean U_Actual_Door_1 of the IE national TABULA rows of variant 001")
        assert door.adjustment_factor == 1.0

    def test_a_dutch_usual_refurbishment_reports_its_own_door_u_value(self) -> None:
        """NL.N.SFH.03 002 states a door area but no refurbished U-value; the reported door would otherwise lose no heat."""
        door = ArchetypeEnvelope.of("NL.N.SFH.03.Gen.ReEx.001.002", 140).elements[ThermalElement.DOOR]

        assert door.u_value_in_watt_per_m2_per_kelvin == 3.5
        assert door.origin == "TABULA row, U_Door_1, because U_Actual_Door_1 is 0 and the row states no door measure"
        assert door.adjustment_factor == 1.0

    def test_the_floor_keeps_the_rows_adjustment_factor(self) -> None:
        """An element left to the row keeps the row's b_Transmission 0.5, not a fixed factor."""
        floor = ArchetypeEnvelope.of("IE.N.SFH.05.Gen.ReEx.001.001", 140).elements[ThermalElement.FLOOR]

        assert "U_Actual_Floor_1" in floor.origin
        assert floor.adjustment_factor == 0.5
        assert floor.adjustment_factor_from_row

    def test_a_facade_of_the_default_german_row_is_weighted_over_its_sub_areas(self) -> None:
        """DE.N.SFH.05's facade mixes a b=1 outside wall with a b=0 unheated-space wall; the weighted factor is 0.9469."""
        facade = ArchetypeEnvelope.of("DE.N.SFH.05.Gen.ReEx.001.002", 140).elements[ThermalElement.FACADE]

        assert facade.adjustment_factor == pytest.approx(0.9468932965360708)
        assert facade.adjustment_factor != 1.0
        assert facade.adjustment_factor_from_row

    @pytest.mark.parametrize("code", ["IE.N.SFH.10.Gen.ReEx.001.002", "IE.N.SFH.99.Gen.ReEx.001.001"])
    def test_a_code_the_table_lacks_is_refused(self, code: str) -> None:
        """Every entry point refuses it as unresolvable, not with the Building's IndexError."""
        with pytest.raises(TabulaUnresolvable, match=code.replace(".", r"\.")):
            ArchetypeEnvelope.of(code, 140)
        with pytest.raises(TabulaUnresolvable, match=code.replace(".", r"\.")):
            ArchetypeEnvelope.for_code(BuildingCode(code=code, typology="SFH", notes=()), 140)

    def test_a_row_with_an_unclear_roof_is_refused_by_name(self) -> None:
        """Hungary's SFH band 03 is one of the 21 rows no building can be made of; the reason comes from the building model."""
        with pytest.raises(TabulaUnresolvable, match=r"^TABULA building HU\.N\.SFH\.03\.Gen\.ReEx\.001\.001: the tilt of its roof is unknown"):
            ArchetypeEnvelope.of("HU.N.SFH.03.Gen.ReEx.001.001", 140)

    @pytest.mark.parametrize("country", [member.value for member in Country])
    def test_no_country_of_the_contract_has_a_row_no_building_can_be_made_of(self, country: str) -> None:
        """Fails if a country a request may name gets houses HiSim refuses, whatever type, age and refurbishment they have."""
        codes = [code for code in sorted(TabulaIndex.codes()) if code.startswith(f"{country}.")]
        assert codes
        for code in codes:
            ArchetypeEnvelope.of(code, 140)

    def test_a_written_u_value_switches_to_the_fixed_factor_whatever_the_rows(self) -> None:
        """AT.N.SFH.01's floor row factor is the weighted ~0.5851; a stated or insulated floor uses the fixed 0.5.

        Kept by owner decision (2026-09-26); the mapping note of a defaulted-then-insulated
        element names both numbers.
        """
        elements = ArchetypeEnvelope.of("AT.N.SFH.01.Gen.ReEx.001.001", 140).elements

        assert elements[ThermalElement.FLOOR].adjustment_factor == pytest.approx(0.5850545802677629)
        assert elements[ThermalElement.FLOOR].fixed_adjustment_factor == pytest.approx(0.5)
        for element in (ThermalElement.ROOF, ThermalElement.FACADE, ThermalElement.WINDOW, ThermalElement.DOOR):
            assert elements[element].fixed_adjustment_factor == pytest.approx(1.0)


@pytest.mark.base
class TestEveryRowIsSelectable:
    """The former usable-row rule is gone: no row is refused for its geometry any more.

    ``IE.N.SFH.05`` has 29.01 m2 of windows but no door area in the table; it used to be skipped
    for a neighbouring band unless the request carried both areas. The ``Building`` gives it
    TABULA's estimated door now, so the exact band is used again, with or without areas.
    """

    def test_the_mockups_house_lands_on_its_own_band(self) -> None:
        """1975 is band 05's range, and band 05 is used exactly, with no substitution note."""
        selection = select(TabulaBuildingType.SFH, 1975)

        assert selection.code == "IE.N.SFH.05.Gen.ReEx.001.001"
        assert not selection.is_approximated()

    def test_a_band_without_an_existing_state_row_is_never_selected(self) -> None:
        """``IE.N.TH.10`` has only variants 031-053 and no ``001``, so a 2015 terraced house takes band 09 with a note."""
        assert "IE.N.TH.10.Gen.ReEx.001.031" in TabulaIndex.codes()

        selection = select(TabulaBuildingType.TH, 2015)

        assert selection.code == "IE.N.TH.09.Gen.ReEx.001.001"
        assert any("nearest band 09" in note for note in selection.notes)

    def test_a_country_with_no_typology_is_refused(self) -> None:
        """Portugal has no codes at all, which the request validation turns into a named problem."""
        with pytest.raises(TabulaUnresolvable):
            select(TabulaBuildingType.SFH, 1990, country="PT")

    def test_a_spanish_house_is_called_mediterranean(self) -> None:
        """The band fits, and the typology is still an approximation: it describes one region of the country."""
        selection = select(TabulaBuildingType.SFH, 1970, country="ES")

        assert selection.code == "ES.ME.SFH.04.Gen.ReEx.001.001"
        assert selection.is_approximated()
        assert "Mediterranean house type" in selection.notes[0]

    def test_the_notes_of_a_row_are_its_corrections_and_remarks(self) -> None:
        """The adobe wall is a remark; an Irish row has nothing to say."""
        adobe = select(TabulaBuildingType.SFH, 1890, country="ES")

        assert [note for note in adobe.row_notes if "adobe" in note]
        assert not select(TabulaBuildingType.SFH, 1975).row_notes
