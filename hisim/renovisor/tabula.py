"""Which TABULA archetype row a dwelling is simulated as, for every country the table covers.

The ``Building`` component is parameterised by a TABULA building code, and a calculation request
does not carry one: its home inventory carries a country, a TABULA typology, a construction year and
how far the envelope has been refurbished. This module is the whole derivation, generalised from v1's
Irish-only lookup to every country whose codes follow the generic-example grammar.

The reference dataset is the *IEE TABULA + EPISCOPE* building-typology project (www.episcope.eu),
whose workbook HiSim ships in processed form at
``hisim/inputs/housing/data_processed/episcope-tabula.csv``. It is read exactly as
``hisim/components/building/tabula_derivation.py`` reads it (``sep=";"``, ``decimal=","``,
``encoding="cp1252"``), so the two cannot disagree about a decimal comma or an umlaut.

A selectable code is ``<CC>.<REGION>.<TYPE>.<NN>.Gen.ReEx.001.<VVV>``. The region is ``N``, the whole
country, except for Spain, whose only typology describes the houses of the Mediterranean region
(``ES.ME``). The rows are read with HiSim's corrections
(:class:`~hisim.components.building.tabula_corrections.TabulaCorrections`), as the ``Building`` reads
them. Only the generic examples are indexed; special sub-typologies such as ``IE.N.SFH.01.325SB…`` are deliberately excluded. ``VVV``
is the refurbishment variant, and ``building_config.general.retrofit_status`` chooses it (§5.3 step 3 of the
calculation-request specification): ``unrenovated`` -> ``001``, ``usual_refurb`` -> ``002``,
``advanced_refurb`` -> ``003``, absent -> ``001``. The variant matters although a request may
state every U-value itself: an element it leaves out takes the variant row's U-value, and the
row's air infiltration and thermal-bridge surcharge -- which no request field sets -- apply in
every case, so a refurbished variant is a tighter house even when every U-value is stated. Until
2026-09-26 the variant was always ``001`` and refurbishment was expressed by U-values alone;
that made a household choose between describing every element and being simulated as
unrenovated.

Every variant of the table is indexed, per band, but a band is selectable only through its
``001`` row, the existing state every other variant falls back to. A band without the wanted
variant -- TABULA has no ``002`` for IE SFH and AB band 10, NL band 06 and BE band 05 -- takes ``001``
and the note names the missing variant. A band with no ``001`` row at all (``IE.N.TH.10``) is not a band
of the index.

Two things can go wrong and each has one answer. A country without a typology is a data gap and is
refused with ``location.country.unsupported``. A construction year
outside every band of its typology is clamped to the nearest band, and the note says which band
was wanted. The former third answer -- rows whose door or window area is zero crash the
``Building`` component and are skipped for a neighbouring band -- is gone: the ``Building``
guards a zero door or window area now (hisim-component-physics-4g9.1) and gives a row without a door area
TABULA's estimated door, so every generic-example row is selectable. Only the door and the
window are guarded: a zero floor, wall or roof reference area still divides by zero
(hisim-component-physics-4g9.16), and no generic-example row has one. A missing door area is the only zero area
those rows have.

What the selected row makes of the envelope is not re-derived here: :class:`ArchetypeEnvelope`
asks the ``Building``'s own ``BuildingModelParameters`` for it, so the U-value the report names for an
element the request leaves out is, bit for bit, the one the simulation uses.
"""

import csv
import re
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import ClassVar, Collection, Dict, FrozenSet, List, Mapping, Optional, Tuple

from hisim import utils
from hisim.components.building import BuildingConfig, BuildingModelParameters
from hisim.components.building.tabula_corrections import TabulaCorrections
from hisim.components.building.tabula_derivation import UnclearRoofError
from hisim.renovisor.vocabulary import RetrofitStatus, TabulaBuildingType, ThermalElement


class TabulaUnresolvable(Exception):
    """No TABULA row can be chosen for a dwelling, so the request cannot be simulated.

    Raised for a country and typology the table does not carry, a code it lacks, and a row that does not say how its roof
    lies. The caller turns it into a ``tabula.unresolvable`` or
    ``location.country.unsupported`` problem; it never reaches an exit code of its own.
    """


@dataclass(frozen=True)
class AgeBand:
    """One construction-year class of one (country, typology) pair, with the variants it has.

    Args:
        band: The two-digit band number as it appears in the code, e.g. ``"05"``.
        year_start: The first construction year the band covers.
        year_end: The last one; ``9999`` for the open-ended newest band.
        variants: Every refurbishment variant the table carries for the band, ``001`` always
            among them (a band is indexed through its ``001`` row).
    """

    band: str
    year_start: int
    year_end: int
    variants: FrozenSet[str] = frozenset({"001"})

    def __post_init__(self) -> None:
        """Refuse a band without its existing-state variant ``001``, through which every band is indexed."""
        if "001" not in self.variants:
            raise ValueError(f"age band {self.band} lacks the existing-state variant 001: {sorted(self.variants)}")

    def covers(self, year: int) -> bool:
        """Return whether a construction year falls inside this band's range."""
        return self.year_start <= year <= self.year_end

    def distance_to(self, year: int) -> int:
        """Return how many years separate *year* from this band's range; zero when inside."""
        if year < self.year_start:
            return self.year_start - year
        if year > self.year_end:
            return year - self.year_end
        return 0

    def describe(self) -> str:
        """Return the band and its year range, for a report note."""
        return f"{self.band} ({self.year_start}-{self.year_end})"


@dataclass(frozen=True)
class BuildingCode:
    """One selected TABULA code, with everything the mapping report has to say about it.

    Args:
        code: The full ``<CC>.<REGION>.<TYPE>.<NN>.Gen.ReEx.001.<VVV>`` code.
        typology: The typology the code carries, for the note.
        notes: One sentence per approximation of the typology, its region or the band; empty when the
            code is the exact band of the exact typology.
        variant_note: The sentence naming a variant the band lacks, which the selection
            replaced by ``001``; ``None`` when the wanted variant was used.
    """

    code: str
    typology: str
    notes: Tuple[str, ...]
    variant_note: Optional[str] = None

    @property
    def variant(self) -> str:
        """Return the code's refurbishment variant, its last three digits."""
        return self.code.rsplit(".", 1)[-1]

    def is_approximated(self) -> bool:
        """Return whether the typology, its region or the band was approximated; the variant has its own note."""
        return bool(self.notes)

    @property
    def row_notes(self) -> Tuple[str, ...]:
        """Return what HiSim corrects in the code's row, and what is unusual about it; empty for most rows.

        Example: ``ES.ME.SFH.01``'s rows have the note that their wall is one metre of adobe.
        """
        return TabulaCorrections.shipped().notes_of(self.code)

    @property
    def retrofit_status(self) -> Optional[RetrofitStatus]:
        """Return the status whose variant the code carries, or ``None`` for a variant none selects."""
        return RetrofitStatus.of_variant(self.variant)


class TabulaIndex:
    """The ``(country, typology) -> age bands`` index over the processed TABULA table.

    It is built once per process and cached, because the CSV has some thousands of rows and every
    probe of the capability document asks it the same question. Every variant of every generic
    example is indexed; a band's year range is its ``001`` row's, and a band without a ``001`` row
    is left out, because ``001`` is what every other variant falls back to.
    """

    #: Only the generic examples; the special sub-typologies are excluded on purpose.
    CODE_PATTERN: ClassVar["re.Pattern[str]"] = re.compile(
        r"^(?P<country>[A-Z]{2})\.(?P<region>[A-Z]+)\.(?P<typology>[A-Z]+)\.(?P<band>\d{2})\.Gen\.ReEx\.001\.(?P<variant>\d{3})$"
    )

    #: The region part of a code: a typology of the whole country, unless the country is listed here. TABULA's Spanish
    #: houses are those of the Mediterranean region; HiSim uses them for every Spanish region it has weather for.
    NATIONAL_REGION: ClassVar[str] = "N"
    REGION_BY_COUNTRY: ClassVar[Dict[str, str]] = {"ES": "ME"}

    #: What a report says of a house whose typology describes one region only.
    REGION_NOTES: ClassVar[Dict[str, str]] = {
        "ES": (
            "the house is a Mediterranean house type: TABULA describes Spanish houses for the Mediterranean region only, "
            "and HiSim uses them for every region of Spain it has weather for"
        ),
    }

    #: The existing state: the variant a band is indexed by and every missing variant falls back to.
    EXISTING_STATE: ClassVar[str] = "001"

    #: How the processed table is encoded, as ``building/tabula_derivation.py`` reads it.
    ENCODING: ClassVar[str] = "cp1252"

    #: Its column separator.
    DELIMITER: ClassVar[str] = ";"

    #: The columns the selection reads.
    CODE_COLUMN: ClassVar[str] = "Code_BuildingVariant"
    YEAR_START_COLUMN: ClassVar[str] = "Year1_Building"
    YEAR_END_COLUMN: ClassVar[str] = "Year2_Building"

    @classmethod
    def stem(cls, country: str, typology: str, band: Optional[str] = None) -> str:
        """Return the start of a country's codes: ``ES.ME.SFH.04`` for Spain, SFH and band 04, without a band ``ES.ME.SFH``."""
        region = cls.REGION_BY_COUNTRY.get(country, cls.NATIONAL_REGION)
        return ".".join((country, region, typology) if band is None else (country, region, typology, band))

    @classmethod
    def code(cls, country: str, typology: str, band: str, variant: str) -> str:
        """Return one full code: ``IE.N.SFH.05.Gen.ReEx.001.002`` for Ireland, SFH, band 05 and variant 002."""
        return f"{cls.stem(country, typology, band)}.Gen.ReEx.001.{variant}"

    @classmethod
    @lru_cache(maxsize=1)
    def bands(cls) -> Dict[Tuple[str, str], Tuple[AgeBand, ...]]:
        """Return the age bands of every (country, typology) pair, sorted by band number."""
        years: Dict[Tuple[str, str], Dict[str, Tuple[int, int]]] = {}
        variants: Dict[Tuple[str, str, str], set] = {}
        for match, row in cls._rows():
            key = (match.group("country"), match.group("typology"))
            band = match.group("band")
            variants.setdefault((*key, band), set()).add(match.group("variant"))
            if match.group("variant") != cls.EXISTING_STATE or band in years.get(key, {}):
                continue
            try:
                year_start = int(row[cls.YEAR_START_COLUMN])
                year_end = int(row[cls.YEAR_END_COLUMN])
            except (KeyError, TypeError, ValueError):
                continue
            years.setdefault(key, {})[band] = (year_start, year_end)
        return {
            key: tuple(
                AgeBand(
                    band=band,
                    year_start=year_start,
                    year_end=year_end,
                    variants=frozenset(variants[(*key, band)]),
                )
                for band, (year_start, year_end) in sorted(by_band.items())
            )
            for key, by_band in years.items()
        }

    @classmethod
    @lru_cache(maxsize=1)
    def codes(cls) -> FrozenSet[str]:
        """Return every generic-example code of the table, in every refurbishment variant.

        An expert override is checked against this set, whole code by whole code, so a band that
        exists does not vouch for a variant it lacks.
        """
        return frozenset(match.group(0) for match, _ in cls._rows())

    @classmethod
    @lru_cache(maxsize=1)
    def rows_by_code(cls) -> Mapping[str, Mapping[str, str]]:
        """Return every generic-example row of the table by its code, corrected, each column as the CSV spells it.

        Example: ``rows_by_code()["IE.N.SFH.05.Gen.ReEx.001.002"]["Code_Measure_Wall_1"]`` is
        ``"IE.Wall.Fill Bead10cm.01"``, and its ``"U_Actual_Wall_1"`` is ``"0,320"`` -- a decimal comma,
        as the processed table writes every number. The mapping and each row are read-only, because
        the result is cached for the process.
        """
        return MappingProxyType({match.group(0): MappingProxyType(row) for match, row in cls._rows()})

    @classmethod
    def countries(cls) -> FrozenSet[str]:
        """Return every country code that has generic-example rows in the table."""
        return frozenset(country for country, _ in cls.bands())

    @classmethod
    def typologies(cls, country: str) -> FrozenSet[str]:
        """Return the typologies one country carries."""
        return frozenset(typology for indexed, typology in cls.bands() if indexed == country)

    @classmethod
    def bands_without(cls, variant: str, countries: Collection[str]) -> Tuple[str, ...]:
        """Return every band of the given countries that lacks one refurbishment variant, as sorted code stems.

        Example: ``bands_without("002", ("IE", "NL"))`` names ``IE.N.SFH.10`` but not ``BE.N.SFH.05``, which
        lacks ``002`` too, because Belgium is not among the countries asked for.

        Args:
            variant: The three-digit variant, e.g. ``"002"``.
            countries: The country codes whose bands are listed; a caller passes the countries a request
                may name, so a note never lists a band no request can reach.

        Returns:
            ``<CC>.<REGION>.<TYPE>.<NN>`` per band of *countries* that has no row of *variant*, sorted; empty
            when every such band has one.
        """
        return tuple(
            sorted(
                cls.stem(country, typology, band.band)
                for (country, typology), bands in cls.bands().items()
                if country in countries
                for band in bands
                if variant not in band.variants
            )
        )

    @classmethod
    def _rows(cls) -> List[Tuple["re.Match[str]", Dict[str, str]]]:
        """Return every generic-example row of the processed table, corrected, with its parsed code.

        A country's rows count only in the one region its houses are taken from (:attr:`REGION_BY_COUNTRY`).
        """
        corrections = TabulaCorrections.shipped()
        rows: List[Tuple["re.Match[str]", Dict[str, str]]] = []
        with open(utils.HISIMPATH["housing"], encoding=cls.ENCODING) as handle:
            for row in csv.DictReader(handle, delimiter=cls.DELIMITER):
                match = cls.CODE_PATTERN.match(row.get(cls.CODE_COLUMN, "") or "")
                if match is not None and match.group("region") == cls.REGION_BY_COUNTRY.get(match.group("country"), cls.NATIONAL_REGION):
                    rows.append((match, corrections.applied_to_text_row(row)))
        return rows


class BuildingCodeSelector:
    """Picks the TABULA code one dwelling is simulated as, and says what it approximated.

    Four inputs decide it -- the country, the typology, the construction year and the retrofit
    status. Every generic-example row of the table is selectable: the one zero envelope
    area those rows have, a missing door area, no longer crashes the ``Building`` component
    (hisim-component-physics-4g9.1), so no row is skipped.
    """

    @classmethod
    def select(
        cls,
        country: str,
        tabula_building_type: TabulaBuildingType,
        construction_year: int,
        retrofit_status: Optional[RetrofitStatus] = None,
    ) -> BuildingCode:
        """Return the code for one dwelling.

        Example: ``select("IE", TabulaBuildingType.SFH, 1975)`` is ``IE.N.SFH.05.Gen.ReEx.001.001``.

        Args:
            country: The ISO country code of ``location.country_code``.
            tabula_building_type: The typology the inventory states, taken verbatim.
            construction_year: The year the age band is chosen by.
            retrofit_status: ``building_config.general.retrofit_status``, which selects the variant;
                ``None`` (absent) is ``unrenovated``.

        Returns:
            The selected code with its notes.

        Raises:
            TabulaUnresolvable: When the country and typology have no rows at all.
        """
        typology = tabula_building_type.value
        bands = TabulaIndex.bands().get((country, typology))
        if not bands:
            raise TabulaUnresolvable(
                f"the TABULA table carries no generic-example rows for '{TabulaIndex.stem(country, typology)}'"
            )
        notes: List[str] = [TabulaIndex.REGION_NOTES[country]] if country in TabulaIndex.REGION_NOTES else []
        band, band_note = cls._band(bands, construction_year, country, typology)
        if band_note is not None:
            notes.append(band_note)
        status = retrofit_status if retrofit_status is not None else RetrofitStatus.UNRENOVATED
        return cls.in_band(country, typology, band, status, tuple(notes))

    @classmethod
    def in_band(
        cls,
        country: str,
        typology: str,
        band: AgeBand,
        status: RetrofitStatus,
        notes: Tuple[str, ...] = (),
    ) -> BuildingCode:
        """Return the code one retrofit status selects in a known band, ``001`` with the note where the band lacks the variant.

        Example: ``in_band("IE", "SFH", <band 10>, RetrofitStatus.USUAL_REFURB)`` is
        ``IE.N.SFH.10.Gen.ReEx.001.001`` with a variant note, because TABULA has no ``002`` for that band.

        Args:
            country: The ISO country code.
            typology: The TABULA typology code, e.g. ``"SFH"``.
            band: One band of :meth:`TabulaIndex.bands` for that country and typology.
            status: The retrofit status, which selects the variant.
            notes: The sentences on how the typology, its region or the band was approximated, carried into the code unchanged.

        Returns:
            The code with its notes.
        """
        variant, variant_note = cls._variant(band, status, TabulaIndex.stem(country, typology, band.band))
        code = TabulaIndex.code(country, typology, band.band, variant)
        return BuildingCode(code=code, typology=typology, notes=notes, variant_note=variant_note)

    @classmethod
    def _variant(cls, band: AgeBand, status: RetrofitStatus, stem: str) -> Tuple[str, Optional[str]]:
        """Return the variant a status selects in one band, or ``001`` with the note naming the missing one.

        The note lists every band without the variant in the countries a request may name
        (:meth:`SemanticChecks.accepted_countries`), not the Belgian bands the table also has.
        """
        # request.py imports this module where it needs it, so this import stays local too.
        from hisim.renovisor.request import SemanticChecks  # pylint: disable=import-outside-toplevel

        if status.variant in band.variants:
            return status.variant, None
        return TabulaIndex.EXISTING_STATE, (
            f"the TABULA table has no variant {status.variant} ({status.value}) for {stem}; its "
            f"existing state {TabulaIndex.EXISTING_STATE} is used, as in every band without it "
            f"({', '.join(TabulaIndex.bands_without(status.variant, SemanticChecks.accepted_countries()))})"
        )

    @classmethod
    def _band(
        cls,
        bands: Tuple[AgeBand, ...],
        construction_year: int,
        country: str,
        typology: str,
    ) -> Tuple[AgeBand, Optional[str]]:
        """Return the band a dwelling belongs to and the note explaining any substitution."""
        wanted = next((band for band in bands if band.covers(construction_year)), None)
        if wanted is not None:
            return wanted, None
        nearest = min(bands, key=lambda band: (band.distance_to(construction_year), band.band))
        return nearest, (
            f"no {TabulaIndex.stem(country, typology)} age band covers construction year {construction_year}; "
            f"the nearest band {nearest.describe()} is used"
        )


@dataclass(frozen=True)
class ElementDefault:
    """What the ``Building`` makes of one element whose U-value the request leaves out.

    Args:
        u_value_in_watt_per_m2_per_kelvin: The U-value the simulation uses.
        adjustment_factor: The transmission adjustment factor it is paired with: the
            Building's U-value-times-area-weighted row factor for floor, facade and roof,
            or HiSim's fixed one for window and door.
        adjustment_factor_from_row: Whether that factor is derived from the row's own
            ``b_Transmission`` columns (floor, facade, roof) rather than HiSim's fixed one
            (window, door).
        origin: Where the U-value comes from, in a phrase the report can quote.
        fixed_adjustment_factor: The factor the ``Building`` uses once the element's U-value is
            written -- stated or insulated --, which is HiSim's fixed one (floor 0.5, others 1)
            rather than the row's ``b_Transmission`` (owner decision, 2026-09-26).
    """

    u_value_in_watt_per_m2_per_kelvin: float
    adjustment_factor: float
    adjustment_factor_from_row: bool
    origin: str
    fixed_adjustment_factor: float


@dataclass(frozen=True)
class ArchetypeEnvelope:
    """The envelope one TABULA row gives the ``Building``, as the ``Building`` itself computes it.

    Built by one ``BuildingModelParameters`` over a configuration that states the archetype, the floor
    area and the request's door area and leaves every U-value unset, and read off its
    :py:meth:`~hisim.components.building.BuildingModelParameters.element_values`, so each value here is
    the one the simulation will use for an element the request does not describe: the area-weighted
    average of the row's sub-element U-values with the U-value-times-area-weighted adjustment factor
    the ``Building`` pairs it with (or HiSim's fixed factor for window and door). A row with a door
    area of its own whose refurbished door U-value is ``0`` gets the row's own unrefurbished
    ``U_Door_1`` when that is positive, otherwise the ``Building``'s estimated door U-value.

    Args:
        code: The TABULA code.
        elements: One :class:`ElementDefault` per envelope element.
        air_infiltration_rate_per_hour: The row's ``n_air_infiltration``.
        thermal_bridging_surcharge_in_watt_per_m2_per_kelvin: The surcharge the ``Building`` uses,
            the row's ``delta_U_ThermalBridging`` (0.1 where the row says 0 and
            HiSim's corrections do not confirm it).
    """

    code: str
    elements: Mapping[ThermalElement, ElementDefault]
    air_infiltration_rate_per_hour: float
    thermal_bridging_surcharge_in_watt_per_m2_per_kelvin: float

    #: The outside design temperature the throw-away ``BuildingModelParameters`` is built with. It only
    #: sizes the maximum heating load, which nothing here reads; the envelope does not depend on it.
    DESIGN_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 0.0

    #: The ``Building``'s own name of each request element, as
    #: :py:meth:`BuildingModelParameters.element_values` keys it; only the facade is named differently.
    BUILDING_ELEMENT_NAMES: ClassVar[Dict[ThermalElement, str]] = {
        ThermalElement.ROOF: "roof",
        ThermalElement.FACADE: "wall",
        ThermalElement.FLOOR: "floor",
        ThermalElement.WINDOW: "window",
        ThermalElement.DOOR: "door",
    }

    def u_value(self, element: ThermalElement) -> float:
        """Return the U-value the ``Building`` uses for an element the request leaves out."""
        return self.elements[element].u_value_in_watt_per_m2_per_kelvin

    @classmethod
    def for_code(
        cls,
        code: BuildingCode,
        absolute_conditioned_floor_area_in_m2: float,
        door_area_in_m2: Optional[float] = None,
    ) -> "ArchetypeEnvelope":
        """Return the envelope of a selected code's row; see :meth:`of` for the arguments."""
        return cls.of(code.code, absolute_conditioned_floor_area_in_m2, door_area_in_m2)

    @classmethod
    def of(
        cls,
        code: str,
        absolute_conditioned_floor_area_in_m2: float,
        door_area_in_m2: Optional[float] = None,
    ) -> "ArchetypeEnvelope":
        """Return the envelope of one row, for one floor area and the request's door area.

        Args:
            code: The selected TABULA code.
            absolute_conditioned_floor_area_in_m2: The request's conditioned floor area.
            door_area_in_m2: The request's door area, or ``None``. It is the one area that decides a
                U-value: a row without a door area of its own gets an estimated door U-value only
                when its door has an area. The other areas weigh nothing here -- an element's
                U-value is averaged over the row's own sub-areas -- and are left out, so a window
                area the row cannot place is refused by the run that uses it, not here.

        Returns:
            The envelope, cached per argument tuple: the capability probes ask for the same one
            hundreds of times.

        Raises:
            TabulaUnresolvable: When the code is not a generic-example row of the table, or its row does not say how the
                roof lies, so that no building can be made of it.
        """
        if code not in TabulaIndex.codes():
            raise TabulaUnresolvable(f"'{code}' is not a generic-example row of the processed TABULA table")
        area = None if door_area_in_m2 is None else float(door_area_in_m2)
        return cls._cached(code, float(absolute_conditioned_floor_area_in_m2), area)

    @classmethod
    @lru_cache(maxsize=256)
    def _cached(
        cls,
        code: str,
        absolute_conditioned_floor_area_in_m2: float,
        door_area_in_m2: Optional[float],
    ) -> "ArchetypeEnvelope":
        """Build the envelope once per argument tuple; see :meth:`of`, whose refusal of a row this raises."""
        config = BuildingConfig.for_tabula_code(
            name="Building",
            building_code=code,
            number_of_apartments=1,
            absolute_conditioned_floor_area_in_m2=absolute_conditioned_floor_area_in_m2,
        )
        config.door_area_in_m2 = door_area_in_m2
        config.heating_reference_temperature_in_celsius = cls.DESIGN_TEMPERATURE_IN_CELSIUS
        try:
            information = BuildingModelParameters(config)
        except UnclearRoofError as error:
            raise TabulaUnresolvable(str(error)) from error
        values = information.element_values()
        elements: Dict[ThermalElement, ElementDefault] = {}
        for element, name in cls.BUILDING_ELEMENT_NAMES.items():
            used = values[name]
            elements[element] = ElementDefault(
                u_value_in_watt_per_m2_per_kelvin=float(used.u_value_in_watt_per_m2_per_kelvin),
                adjustment_factor=float(used.adjustment_factor),
                adjustment_factor_from_row=used.adjustment_factor_from_tabula_row,
                origin=used.u_value_origin,
                fixed_adjustment_factor=float(used.fixed_adjustment_factor),
            )
        return cls(
            code=code,
            elements=elements,
            air_infiltration_rate_per_hour=information.air_infiltration_rate_per_hour,
            thermal_bridging_surcharge_in_watt_per_m2_per_kelvin=(
                information.thermal_bridging_surcharge_in_watt_per_m2_per_kelvin
            ),
        )
