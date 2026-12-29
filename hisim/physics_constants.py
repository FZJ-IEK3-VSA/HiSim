"""Physical and chemical properties of energy carriers."""

from dataclasses import dataclass, field
from typing import ClassVar

from dataclasses_json import dataclass_json

from hisim.hydronics import Water
from hisim.loadtypes import LoadTypes


@dataclass_json
@dataclass
class PhysicsConfig:
    """Physics config class.

    Returns physical and chemical properties of different energy carries.

    Sources:
    Schmidt 2020: Wasserstofftechnik  S.170ff
    https://gammel.de/de/lexikon/heizwert---brennwert/4838.
    Values are taken at standard conditions (25°C)
    https://energyfaculty.com/physical-and-thermal-properties/

    Brennwert: Higher heating value gross caloric value, Heizwert: Lower heating value or net caloric value.
    """

    # Solid fuels: each figure as its source states it, once; the per-m3 heating value is their product.
    # density here = bulk density (Schüttdichte), i.e. per Schüttraummeter of the loose fuel.

    # Pellets. Source: https://www.chemie.de/lexikon/Holzpellet.html, "Heizwert Hi größer als 18 MJ/kg = 5 kWh/kg
    # = 3,25 kWh/l" and "Schüttdichte 650 kg/m³"; 18 MJ/kg at 650 kg/m3 is 11.7 GJ/m3.
    PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: ClassVar[float] = 18e6
    PELLETS_BULK_DENSITY_IN_KG_PER_M3: ClassVar[float] = 650
    PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3: ClassVar[float] = (
        PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG * PELLETS_BULK_DENSITY_IN_KG_PER_M3
    )

    # Wood chips. Source: UBA factsheet of 30 Oct 2024
    # (https://www.umweltbundesamt.de/system/files/medien/479/publikationen/factsheet_ansatz_zur_neubewertung_von_co2-emissionen_aus_der_holzverbrennung_0.pdf),
    # table 1, "Holzhackschnitzel": lower heating value 15.6 GJ per tonne of fresh mass at 15 % water content for forest
    # softwood, forest hardwood and industrial residue chips (landscape-care wood: 14.3 GJ/t).
    # The 15.6 is GJ per TONNE; until hisim-cost-data-l07.15 it was read per m3, 17.3 instead of 4.33 kWh/kg, four times too much.
    # Cross-check: FNR "Basisdaten Bioenergie Deutschland", spruce chips at 15 % water: 15.6 MJ/kg, 194 kg/m3.
    WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: ClassVar[float] = 15.6e6
    # Bulk density: the same table's typical German mix, each row's share times its bulk density:
    # forest softwood 59.0 % at 0.295 t/m3, forest hardwood 24.6 % at 0.194, landscape-care wood 13.6 % at 0.295,
    # industrial residue 2.9 % at 0.194: 0.59 * 0.295 + 0.246 * 0.194 + 0.136 * 0.295 + 0.029 * 0.194 = 0.2675 t/m3
    # (the shares, rounded by UBA, add up to 100.1 %), rounded to the table's three decimals: 0.268 t/m3 = 268 kg/m3.
    # UBA labels softwood 0.295 and hardwood 0.194, which the FNR cross-check (spruce, a softwood, at 194 kg/m3)
    # contradicts.
    WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3: ClassVar[float] = 268
    WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3: ClassVar[float] = (
        WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_KG * WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3
    )  # 15.6 MJ/kg times 268 kg/m3 = 4.1808 GJ/m3

    # Road diesel, per litre as filling stations sell it. Source:
    # https://nachhaltigmobil.schule/leistung-energie-verbrauch/, 9.8 kWh per litre of diesel, a lower heating value.
    # Cross-check: 42.6 MJ/kg at 0.83 kg/l, the figures of the heating oil below, are 35.4 MJ/l = 9.8 kWh/l.
    DIESEL_LOWER_HEATING_VALUE_IN_KWH_PER_LITER: ClassVar[float] = 9.8

    # Init
    density_in_kg_per_m3: float
    lower_heating_value_in_joule_per_m3: float
    higher_heating_value_in_joule_per_m3: float
    specific_heat_capacity_in_joule_per_kg_per_kelvin: float

    # Post-Init
    specific_volume_in_m3_per_kg: float = field(init=False)
    lower_heating_value_in_joule_per_kg: float = field(init=False)
    higher_heating_value_in_joule_per_kg: float = field(init=False)
    specific_heat_capacity_in_watthour_per_kg_per_kelvin: float = field(init=False)

    def __post_init__(self) -> None:
        """Post init function.

        These variables are calculated automatically based on init values.
        """
        self.specific_volume_in_m3_per_kg = 1 / self.density_in_kg_per_m3
        self.lower_heating_value_in_joule_per_kg = self.lower_heating_value_in_joule_per_m3 / self.density_in_kg_per_m3
        self.higher_heating_value_in_joule_per_kg = (
            self.higher_heating_value_in_joule_per_m3 / self.density_in_kg_per_m3
        )
        self.specific_heat_capacity_in_watthour_per_kg_per_kelvin = (
            self.specific_heat_capacity_in_joule_per_kg_per_kelvin / 3600
        )

    @classmethod
    def get_properties_for_energy_carrier(cls, energy_carrier: LoadTypes) -> "PhysicsConfig":
        """Get physical and chemical properties from specific energy carrier."""
        if energy_carrier == LoadTypes.GAS:
            # natural gas (here we use the values of methane because this is what natural gas for residential heating mostly consists of)
            return PhysicsConfig(
                density_in_kg_per_m3=0.71750,
                lower_heating_value_in_joule_per_m3=35.895 * 1e6,
                higher_heating_value_in_joule_per_m3=39.819 * 1e6,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=2190,
            )
        if energy_carrier == LoadTypes.GREEN_HYDROGEN:
            return PhysicsConfig(
                density_in_kg_per_m3=0.08989,
                lower_heating_value_in_joule_per_m3=10.783 * 1e6,
                higher_heating_value_in_joule_per_m3=12.745 * 1e6,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=14200,
            )
        if energy_carrier == LoadTypes.OIL:
            return PhysicsConfig(
                density_in_kg_per_m3=0.83 * 1e3,
                lower_heating_value_in_joule_per_m3=35.358 * 1e9,
                higher_heating_value_in_joule_per_m3=37.682 * 1e9,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=1970,
            )
        if energy_carrier == LoadTypes.PELLETS:
            # density and heating value: see the PELLETS_* class constants
            # higher heating value of pellets unknown -> set to lower heating value
            return PhysicsConfig(
                density_in_kg_per_m3=cls.PELLETS_BULK_DENSITY_IN_KG_PER_M3,
                lower_heating_value_in_joule_per_m3=cls.PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                higher_heating_value_in_joule_per_m3=cls.PELLETS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=2500,
            )
        if energy_carrier == LoadTypes.WOOD_CHIPS:
            # density and heating value: see the WOOD_CHIPS_* class constants
            # source heat capacity: https://www.schweizer-fn.de/stoff/wkapazitaet/wkapazitaet_baustoff_erde.php
            # higher heating value of wood chips unknown -> set to lower heating value
            return PhysicsConfig(
                density_in_kg_per_m3=cls.WOOD_CHIPS_BULK_DENSITY_IN_KG_PER_M3,
                lower_heating_value_in_joule_per_m3=cls.WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                higher_heating_value_in_joule_per_m3=cls.WOOD_CHIPS_LOWER_HEATING_VALUE_IN_JOULE_PER_M3,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=2000,  # estimated based on values for different woods
            )
        if energy_carrier == LoadTypes.WATER:
            # The specific heat and the density are the hydronics library's (992 kg/m3, water at 40 degC), so the
            # heat distribution system's pipe water and the storages hold water of the same density.
            return PhysicsConfig(
                density_in_kg_per_m3=Water.DENSITY_KG_PER_M3,
                lower_heating_value_in_joule_per_m3=0,
                higher_heating_value_in_joule_per_m3=0,
                specific_heat_capacity_in_joule_per_kg_per_kelvin=Water.SPECIFIC_HEAT_J_PER_KG_K,
            )

        raise ValueError(f"Energy carrier {energy_carrier} not implemented in PhysicsConfig yet.")
