"""The PV configuration: which array, on which roof, with which module and inverter.

Holds :class:`PVSystemConfig`, its ``rooftop`` preset, the law that sizes an array to the roof it
stands on and the sizing fact ``pv_peak_power_in_watt`` that the battery and the charging station
are read off. :class:`PVLibModuleAndInverterEnum`, which names the database a module's and an
inverter's parameters come from, lives in :mod:`hisim.components.generic_pv_system.calculation`
and is imported from there; the package ``__init__`` explains why. The configuration declares the array's
preparation step, whose functions are in :mod:`hisim.components.generic_pv_system.preparation`.
"""

from dataclasses import dataclass, field
from typing import ClassVar, Dict, Optional, Tuple

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.components.generic_pv_system import calculation
from hisim.components.generic_pv_system.calculation import GenericInverter, PVLibModuleAndInverterEnum, PvSeriesInputs
from hisim.components.generic_pv_system.preparation import PvSeriesStep
from hisim.config import (
    ComponentID,
    ConfigBase,
    ConfigSizingError,
    FactContribution,
    OwnFields,
    Sizable,
    Size,
    SizingContext,
    SizingLaw,
    concrete,
    law,
    preset,
    sized_field,
)
from hisim.preparation.step import PreparationStep, PreparedKind


@dataclass(frozen=True)
class PVModule:
    """The two numbers a rooftop array is sized with: how much roof one module takes and what it gives.

    Example: the Trina Solar TSM-435NE09RC.05 is ``PVModule(area_in_m2=1.98,
    power_in_watt=435.16)``, an efficiency of 21.98 % at the standard 1000 W/m². A row of
    :attr:`PVSystemConfig.MODULES` holds one of these, so a module is added to the repository as
    an entry rather than as a branch in the sizing arithmetic.
    """

    area_in_m2: float
    power_in_watt: float


def _rooftop_power_in_watt(ctx: SizingContext, own: OwnFields) -> float:
    """Computes a rooftop array's power from the roof it stands on and the module it is built of.

    The law behind the ``power_in_watt`` field of :class:`PVSystemConfig`: usable roof area times
    the module's power per square metre, times the share of that maximum the author wants
    installed. The arithmetic and the module table stay in
    :meth:`PVSystemConfig.size_pv_system`, which this function only feeds, so a module's area and
    rating are written down in one place.

    The share is applied exactly once, in :meth:`PVSystemConfig.size_pv_system`, so what the field
    ends up holding is the array that is built rather than a maximum, and a record of this
    configuration replays to the same array.

    Args:
        ctx: The sizing facts of the surrounding system; ``roof_area_in_m2`` is read from it,
            contributed by the building the array stands on.
        own: The sibling fields of the configuration being resolved, for the share and for the
            module the array is built of.

    Returns:
        float: The array's power in watt, rounded to two decimals.

    Raises:
        ConfigSizingError: If the context carries no roof area, so the law has nothing to size
            from.
        ValueError: If the module and database pair is not one :attr:`PVSystemConfig.MODULES`
            holds.
    """
    roof_area_in_m2 = ctx.one("roof_area_in_m2")
    if roof_area_in_m2 is None:
        raise ConfigSizingError(
            "a rooftop array is sized from 'roof_area_in_m2', which this context does not carry. "
            "Resolve the PV configuration against a context a building contributed to, or pin "
            "'power_in_watt' to the array's power."
        )
    return PVSystemConfig.size_pv_system(
        rooftop_area_in_m2=roof_area_in_m2,
        share_of_maximum_pv_potential=own.value_of("share_of_maximum_pv_potential"),
        module_name=own.value_of("module_name"),
        module_database=own.value_of("module_database"),
    )


@dataclass_json
@dataclass
class PVSystemConfig(ConfigBase):
    """Configuration of the PVSystem class.

    The named default array is :meth:`preset_rooftop`, which is the field defaults and a name;
    ``power_in_watt`` is sizable, so the preset leaves it ``AUTO`` and ``.resolve(ctx)`` computes
    it from the roof the array stands on. An author who knows the array's power pins the field
    instead.

    The default inverter is the generic PVWatts V5 inverter (:class:`GenericInverter`), sized from the array's
    peak power at a DC/AC ratio of 1.1. A database row named in ``inverter_name`` instead is a microinverter,
    one per module; a row far larger than one module is refused.

    Where the inverter stands is sizable too: ``installation_location`` follows the building's technical room
    unless a file pins it. It decides where the inverter's loss goes, into the building's heated zone or out of
    the house (``roadmap/device_location_spec.md``, D-d and D-h; bead hisim-device-location-820d.5).
    """

    MAIN_CLASS = "hisim.components.generic_pv_system.PVSystem"

    #: Area and peak power of the modules this repository carries data for, keyed by the module
    #: name together with the database its electrical parameters are read from — the pair is the
    #: key because the same name in a different database is a different module. A module is added
    #: to the repository by adding a row here.
    MODULES: ClassVar[Dict[Tuple[str, PVLibModuleAndInverterEnum], PVModule]] = {
        ("Hanwha HSL60P6-PA-4-250T [2013]", PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE): PVModule(
            area_in_m2=1.65, power_in_watt=250.0
        ),
        ("Trina Solar TSM-435NE09RC.05", PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE): PVModule(
            area_in_m2=1.98, power_in_watt=435.16
        ),
    }

    #: Fraction of a roof's gross area an array can actually cover, once shading, chimneys and
    #: walkways are deducted. See p. 18 of https://www.mdpi.com/1996-1073/15/15/5536.
    USABLE_ROOF_FRACTION: ClassVar[float] = 0.6

    #: Sizing law of the array's power: the usable part of the roof, filled with the configured
    #: module, times the share of that maximum the author wants installed. Named as a ClassVar so
    #: that the field declaration reads as one line.
    ROOFTOP_POWER_LAW: ClassVar[SizingLaw] = law(
        _rooftop_power_in_watt,
        reads=(Size.ROOF_AREA_IN_M2,),
        fields=("share_of_maximum_pv_potential", "module_name", "module_database"),
        description=(
            "USABLE_ROOF_FRACTION * Size.ROOF_AREA_IN_M2 / the module's area, times its watt"
            ' peak, times Self("share_of_maximum_pv_potential"), rounded to 2 decimals'
        ),
    )

    component_id: ComponentID
    #: The year the array is simulated in.
    time: int = 2019
    location: str = "Aachen"
    module_name: str = "Trina Solar TSM-435NE09RC.05"
    integrate_inverter: bool = True
    #: The generic PVWatts inverter of the whole array, or the database row of a microinverter, one per
    #: module. Where the inverter stands is decided by ``installation_location`` alone: an author who names a
    #: roof-mounted microinverter row also pins ``installation_location: OUTDOORS``, or its loss is booked
    #: where the technical room is.
    inverter_name: str = GenericInverter.PVWATTS.value
    module_database: PVLibModuleAndInverterEnum = PVLibModuleAndInverterEnum.CEC_MODULE_DATABASE
    inverter_database: PVLibModuleAndInverterEnum = PVLibModuleAndInverterEnum.CEC_INVERTER_DATABASE
    #: Orientation of the array in degrees, 180 being due south.
    azimuth: float = field(default=180, metadata={"unit": lt.Units.DEGREES})
    #: Inclination of the array against the horizontal, in degrees.
    tilt: float = field(default=30, metadata={"unit": lt.Units.DEGREES})
    #: How much of the roof's potential is built, as a fraction in [0, 1].
    share_of_maximum_pv_potential: float = field(default=1.0, metadata={"unit": lt.Units.ANY})
    #: The share of the electricity the array loses on the way from an ideal, clean and unshaded module to the meter,
    #: beside what the calculation counts by itself: the modules' temperature and their weaker conversion of low light,
    #: and the inverter. In percent, taken off in every step.
    #:
    #: The default is that of PVWatts, whose loss list leaves out the same things: soiling 2, shading 3, mismatch 2,
    #: wiring 2, connections 0.5, light-induced degradation 1.5, nameplate rating 1 and availability 3 %, multiplied
    #: to 14 % (A. P. Dobos, "PVWatts Version 5 Manual", NREL/TP-6A20-62641, 2014, Table 6 and Eqn. 9). Snow and age are 0
    #: in it. A plausible range is 10 to 17: PVGIS's default of 14 % includes the inverter, which leaves 11 % here
    #: (JRC, PVGIS FAQ, "System loss"), and an average home system reaches a performance ratio of only 76 to 78 %
    #: (Leloux et al., "Performance Analysis of 10,000 Residential PV Systems in France and Belgium", 2011).
    #: Not in it: the reflection of the glass, 3 to 3.5 % a year, which the Sandia module model counts and the CEC model of
    #: the default module does not. State 0 for an array whose losses are known and counted elsewhere.
    system_loss_in_percent: float = field(default=14.0, metadata={"unit": lt.Units.PERCENT})
    load_module_data: bool = False
    source_weight: int = 0
    #: CO2 footprint of investment in kg. Unset throughout the repository, which is what makes
    #: postprocessing look the array up in the device database instead.
    device_co2_footprint_in_kg: Optional[float] = None
    #: cost for investment in Euro
    investment_costs_in_euro: Optional[float] = None
    #: lifetime in years
    lifetime_in_years: Optional[float] = None
    # maintenance cost in euro per year
    maintenance_costs_in_euro_per_year: Optional[float] = None
    # subsidies as percentage of investment costs
    subsidy_as_percentage_of_investment_costs: Optional[float] = None
    predictive_control: bool = False
    prediction_horizon: Optional[int] = None
    #: The array's power. Sizable: left ``AUTO`` it is computed by :data:`ROOFTOP_POWER_LAW` from
    #: the roof area the building contributes. Marked as the capacity field for the cost engine.
    power_in_watt: Sizable[float] = sized_field(
        rule=ROOFTOP_POWER_LAW,
        unit=lt.Units.WATT,
        metadata={"capacity": True},
        note="usable roof area times the module's power per m², times the share of it that is installed",
    )
    #: Where the array's inverter stands: in the heated zone, in an unheated space or outdoors. Sizable: left
    #: ``AUTO`` it follows the building's technical room, the fact ``technical_room_location``: the string inverter
    #: of a single-family house is usually mounted close to the meter cabinet, which stands in the house connection
    #: room of DIN 18012, the technical room (an installer's practice for a short AC line, not a measured share). A
    #: file pins it for an inverter elsewhere, ``OUTDOORS`` for a module inverter on the roof or one in the garage.
    #: It decides only where the inverter's loss goes, into the building's heated zone or out of the house: pvlib's
    #: inverter model does not depend on the temperature of the surroundings. The modules' own loss is on the roof
    #: whatever this says.
    installation_location: Sizable[lt.InstallationLocation] = sized_field(
        rule=Size.TECHNICAL_ROOM_LOCATION, value_type=lt.InstallationLocation
    )

    #: The array's resolved peak power, contributed for the components that are sized from the
    #: generator they stand beside (the battery, the charging station). The compute runs after
    #: this config was sized, so ``power_in_watt`` is a number here whether an author pinned it or
    #: the rooftop law derived it. With several arrays in one system each contributes its own value:
    #: the battery's laws sum all of them (``Sum(Many(...))``), and a consumer that means some of
    #: them names each as "<its name>.pv_peak_power_in_watt" in its ``sizing_sources``.
    SIZING_CONTRIBUTIONS: ClassVar[Tuple[FactContribution, ...]] = (
        FactContribution(
            facts=("pv_peak_power_in_watt",),
            compute=lambda config, ctx: {"pv_peak_power_in_watt": concrete(config.power_in_watt)},
        ),
    )

    #: The array's one preparation step (``roadmap/preparation_phase_spec.md`` §4.2): its power ratios over the run's
    #: window, computed from the prepared weather, keyed by the producer's code and inputs and filed in the cache.
    PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = (
        PreparationStep(
            kind=PreparedKind.PV_POWER_RATIO_SERIES,
            reads=(PreparedKind.WEATHER_SERIES,),
            requests_of=PvSeriesStep.requests_of,
            produce_missing=PvSeriesStep.produce_missing,
            key_module=calculation,
            filed_request_types=(PvSeriesInputs,),
        ),
    )

    def __post_init__(self) -> None:
        """Normalize ``GenericInverter`` to its string value and refuse a share or a system loss outside its range.

        The share is a fraction in ``[0, 1]``: the rooftop law multiplies the array's maximum by
        it, so a percentage typed as ``50`` sizes a fifty-fold rooftop and a negative share sizes a
        generator that consumes -- each producing a run that finishes and reports plausible
        numbers for a question nobody asked. It is also the provenance a record carries beside the
        power it explains, so a value outside the range is a record that cannot be read back as
        one. The system loss is checked for the same reason. ``power_in_watt`` is a sizable field, not checked here, and may still
        hold ``AUTO`` or a law at construction time. A :class:`GenericInverter` enum member passed
        as ``inverter_name`` is normalized to its plain string value so recorded YAML round-trips.

        Raises:
            ValueError: If ``share_of_maximum_pv_potential`` lies outside ``[0, 1]`` or ``system_loss_in_percent``
                outside ``[0, 100)``.
        """
        if isinstance(self.inverter_name, GenericInverter):
            self.inverter_name = self.inverter_name.value
        if not 0.0 <= self.share_of_maximum_pv_potential <= 1.0:
            raise ValueError(
                "The share of the maximum PV potential is a fraction between 0 and 1, not "
                f"{self.share_of_maximum_pv_potential}. It is multiplied onto the array's maximum "
                "power, so a percentage or a negative value would size a different array in silence."
            )
        if not 0.0 <= self.system_loss_in_percent < 100.0:
            raise ValueError(
                f"The PV system loss is a percentage from 0 to below 100, not {self.system_loss_in_percent}. The array's "
                "electricity is reduced by it in every step."
            )

    @preset
    @classmethod
    def preset_rooftop(cls, name: str) -> "PVSystemConfig":
        """The fleet's rooftop array, scaled to the roof it stands on.

        The field defaults are this array: south-facing at thirty degrees, built of Trina Solar
        TSM-435NE09RC.05 modules from the CEC module database behind the generic PVWatts V5 inverter,
        sized at a DC/AC ratio of 1.1 from the array's power, filling the whole usable roof. The
        inverter is a device of the technical room, the location the preset's
        ``installation_location`` follows. What the preset does not fix is the
        array's power: ``power_in_watt`` stays ``AUTO`` so that :data:`ROOFTOP_POWER_LAW` derives
        it from the building's roof area, and an author who knows the power pins the field
        instead. Nor does it fix where the inverter stands: ``installation_location`` stays
        ``AUTO`` and follows the building's technical room.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            PVSystemConfig: The preset configuration, with ``power_in_watt`` and the location unsized.
        """
        return cls(component_id=ComponentID(name=name))

    @classmethod
    def size_pv_system(
        cls,
        rooftop_area_in_m2: float,
        share_of_maximum_pv_potential: float,
        module_name: str,
        module_database: PVLibModuleAndInverterEnum,
    ) -> float:
        """Returns the power an array of the given module fills the given roof with.

        The physics behind the ``power_in_watt`` field: :attr:`USABLE_ROOF_FRACTION` of the roof
        is divided by the module's area and multiplied by the module's rating, and the share the
        author wants installed is applied to the result -- exactly once, so the number returned is
        the array that is built, not a maximum.

        Example: a 120 m² roof covered with Trina Solar TSM-435NE09RC.05 modules at a share of
        1.0 gives ``120 * 0.6 / 1.98 * 435.16``, i.e. 15 824.0 watt.

        Args:
            rooftop_area_in_m2: The building's gross roof area.
            share_of_maximum_pv_potential: The fraction of the usable roof that is covered.
            module_name: The PV module the array is built of.
            module_database: The database that module's parameters come from.

        Returns:
            float: The array's power in watt, rounded to two decimals.

        Raises:
            ValueError: If the module and database pair has no row in :attr:`MODULES`. A
                ``config:`` override of ``module_name`` alone reaches this, which is why the
                message names both halves of the pair and lists the pairs that do have a row.
        """
        module = cls.MODULES.get((module_name, module_database))
        if module is None:
            known = ", ".join(f"({name!r}, {database.name})" for name, database in cls.MODULES)
            database_name = getattr(module_database, "name", module_database)
            raise ValueError(
                f"No area and rating are known for the module ({module_name!r}, "
                f"{database_name}), so an array of it cannot be sized. The module and "
                f"database pairs this repository carries are: {known}."
            )
        effective_rooftop_area_in_m2 = rooftop_area_in_m2 * cls.USABLE_ROOF_FRACTION
        total_pv_power_in_watt = (
            effective_rooftop_area_in_m2 / module.area_in_m2 * module.power_in_watt
        ) * share_of_maximum_pv_potential
        return round(total_pv_power_in_watt, 2)
