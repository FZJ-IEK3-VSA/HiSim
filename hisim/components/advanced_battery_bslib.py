""" Battery implementation built upon the bslib library. It contains a Battery Class together with its Configuration and State. """

# Import packages from standard library or the environment e.g. pandas, numpy etc.
import dataclasses
import math
from typing import ClassVar, List, Tuple, Optional
from dataclasses import dataclass
from bslib import bslib as bsl
from dataclasses_json import dataclass_json

import pandas as pd

# Import modules from HiSim
from hisim.component import (
    PhysicsComponent,
    ComponentConnection,
    ComponentInput,
    ComponentOutput,
    SingleTimeStepValues,
    OpexCostDataClass,
    CapexCostDataClass,
)
from hisim.config import (
    ComponentID,
    ConfigBase,
    DisplayConfig,
    Many,
    Min,
    Self,
    Sizable,
    Size,
    SizingLaw,
    Sum,
    concrete,
    preset,
    sized_field,
)
from hisim.components.configuration import EmissionFactorsAndCostsForFuelsConfig
from hisim.components.controller_l1_battery import BatteryController
from hisim.economics.facts import ComponentCostFacts, CostRelevance
from hisim.energy_port import EnergyPort
from hisim.economics.uncertainty import UncertainValue
from hisim.loadtypes import (
    LoadTypes,
    Units,
    InandOutputType,
    ComponentType,
    EnergyBalanceCarrier,
    EnergyRole,
    InstallationLocation,
)
from hisim.simulationparameters import SimulationParameters
from hisim import log
from hisim.postprocessing.kpi_computation.kpi_structure import KpiTagEnumClass, KpiEntry, KpiHelperClass
from hisim.postprocessing.cost_and_emission_computation.capex_computation import CapexComputationHelperFunctions


@dataclass_json
@dataclass
class BatteryConfig(ConfigBase):
    """Battery Configuration.

    Both power numbers are sizable. The class laws size the battery to the household's mean daily
    electricity consumption and to **every** PV array it stands beside: :data:`CAPACITY_LAW` caps the
    consumption term at the PV peak power summed over the arrays its ``sizing_sources`` list names
    (``Sum(Many(...))``, ``assemblies_spec.md`` §6, D10), which is what an assembly's ``many: true``
    fact port lowers to; without a ``sizing_sources`` line they read every array of the system. The
    capacity is floored at the smallest usual home storage and rounded to half a kilowatt hour, and
    :data:`INVERTER_POWER_LAW` follows that rounded capacity at a C-rate of 0.5. The named default
    battery, :meth:`preset_sized_to_pv`, leaves both fields ``AUTO`` to these laws (D27). An author
    who knows the device pins the two fields instead, always both: a battery that states one of them
    and leaves the other ``AUTO`` is refused at sizing (:data:`SIZED_TOGETHER`).

    Where the battery stands is sizable too: ``installation_location`` follows the building's technical room unless a
    file pins it, for example ``OUTDOORS`` for a battery in the garage. It decides where the battery's losses go, into
    the building's heated zone or out of the house (``roadmap/device_location_spec.md``, D-d and D-h).
    """

    MAIN_CLASS = "hisim.components.advanced_battery_bslib.Battery"

    #: The capacity and the inverter power are stated together or not at all (owner, 2026-10-15). Each
    #: has its own law from the household and PV, so a capacity stated alone would be built with a power
    #: derived from the rounded capacity that the capacity changes, a C-rate nobody chose; the sizing
    #: kernel refuses it with "state both or neither" (``hisim.config.sizing.SizedTogether``, ``EF-4J``
    #: in an energy-system file).
    SIZED_TOGETHER: ClassVar[Tuple[Tuple[str, ...], ...]] = (
        ("custom_battery_capacity_generic_in_kilowatt_hour", "custom_pv_inverter_power_generic_in_watt"),
    )

    #: Share of the household's mean daily electricity consumption the battery is sized to, dimensionless:
    #: 0.6. Owner decision 2026-12-10, amended 2026-12-19 (Option A).
    CAPACITY_SHARE_OF_MEAN_DAILY_CONSUMPTION: ClassVar[float] = 0.6

    #: Most storage per kilowatt peak of every PV array, in kWh per kWp: 1.5. Owner decision 2026-12-10,
    #: amended 2026-12-19 (Option A).
    PV_CAPACITY_CAP_IN_KILOWATT_HOUR_PER_KILOWATT_PEAK: ClassVar[float] = 1.5

    #: Smallest battery the law sizes, in kWh: 5.0, the lower end of usual home storage; it wins over the
    #: PV cap. Owner decision 2026-12-10, amended 2026-12-19 (Option A).
    CAPACITY_FLOOR_IN_KILOWATT_HOUR: ClassVar[float] = 5.0

    #: Step the capacity is rounded to, in kWh: 0.5, the usual marketed half-kilowatt-hour steps. Owner
    #: decision 2026-12-10, amended 2026-12-19 (Option A).
    CAPACITY_ROUNDING_STEP_IN_KILOWATT_HOUR: ClassVar[float] = 0.5

    #: Charging and discharging power per kilowatt hour of capacity, in W per kWh: 500, the 0.5 C rate the
    #: catalogue and the translator use for an unstated power. Owner decision 2026-12-19 (Option A);
    #: the vendored RenoVisor contract's ``measures.yaml``, battery_system measure, states the same rule.
    INVERTER_POWER_PER_CAPACITY_IN_WATT_PER_KILOWATT_HOUR: ClassVar[float] = 500.0

    #: Sizing law of the battery's capacity: the smaller of 0.6 of the household's mean daily electricity
    #: consumption (the year's consumption from the sizing fact over 365 days) and 1.5 kWh per kWp of every
    #: PV array the battery is sized to, floored at 5 kWh (the floor wins over the PV cap) and rounded to
    #: 0.5 kWh. Owner decision 2026-12-10, amended 2026-12-19 (Option A). Named as a ClassVar so the field
    #: declaration reads as one line and the rule is written down in one place.
    CAPACITY_LAW: ClassVar[SizingLaw] = Min(
        CAPACITY_SHARE_OF_MEAN_DAILY_CONSUMPTION
        * (Size.HOUSEHOLD_ELECTRICITY_CONSUMPTION_IN_KWH_PER_YEAR * (1.0 / 365.0)),
        PV_CAPACITY_CAP_IN_KILOWATT_HOUR_PER_KILOWATT_PEAK
        * (Sum(Many(Size.PV_PEAK_POWER_IN_WATT)) * 1e-3),
    ).at_least(CAPACITY_FLOOR_IN_KILOWATT_HOUR).rounded_to(CAPACITY_ROUNDING_STEP_IN_KILOWATT_HOUR)

    #: Sizing law of the charging and discharging power: 500 W per kWh of the rounded capacity, a C-rate of
    #: 0.5 (half the capacity per hour). Owner decision 2026-12-19 (Option A). It reads the sibling capacity
    #: field so that the inverter follows the rounded capacity the battery is actually built with.
    INVERTER_POWER_LAW: ClassVar[SizingLaw] = (
        Self("custom_battery_capacity_generic_in_kilowatt_hour")
        * INVERTER_POWER_PER_CAPACITY_IN_WATT_PER_KILOWATT_HOUR
    )

    #: structured identity (name, building, unit) of the component
    component_id: ComponentID
    #: Priority of the device in the energy management hierarchy: the higher the number, the lower the
    #: priority. Source: an implementation convention, not a physical quantity -- 1 is the default rank
    #: of ``BatteryConfig`` and the recorded fleet (a second instance shifts rank by ``+1``, as in
    #: ``system_setups/dynamic_components.py``; the assembly layer assigns batteries EMS rank 6 under
    #: the ``default + k`` rule of owner decision 2026-10-07).
    source_weight: int = 1
    #: The battery to look up in the bslib database, by that database's own identifier. SG1 is its generic
    #: lithium-ion AC system, the only one that scales to any capacity and inverter power; HiSim gives it the idle
    #: loss and standby draw measured on current home storage (:class:`BslibMeasuredIdleLosses`). Any other system,
    #: such as S2 (Siemens Junelight 9.9), keeps bslib's own lab-measured parameters and its own size.
    system_id: str = "SG1"
    #: Energy the battery charged over the run, in kWh. Source: not an author's input and not an initial
    #: state (the start charge is :attr:`Battery.INITIAL_STATE_OF_CHARGE`); the component starts this
    #: accumulator at 0 and writes the run's charged energy (excluding idle standby draw) into it in
    #: post-processing (``get_cost_opex``), rounded to 0.1 kWh, where :meth:`Battery.get_battery_aging_information`
    #: reads it to count virtual full charge cycles.
    charge_in_kwh: float = 0
    #: Energy the battery discharged over the run, in kWh. Source: not an author's input and not an initial
    #: state (the start charge is :attr:`Battery.INITIAL_STATE_OF_CHARGE`); the component starts this
    #: accumulator at 0 and writes the run's discharged energy into it in post-processing (``get_cost_opex``),
    #: rounded to 0.1 kWh, for reporting (:meth:`Battery.write_to_report`; aging reads :attr:`charge_in_kwh`).
    discharge_in_kwh: float = 0
    #: CO2 footprint of investment in kg. Unset throughout the repository, which is what makes
    #: postprocessing look the device up in the cost database instead.
    device_co2_footprint_in_kg: Optional[float] = None
    #: cost for investment in Euro
    investment_costs_in_euro: Optional[float] = None
    #: lifetime in years
    lifetime_in_years: Optional[float] = None
    # maintenance cost in euro per year
    maintenance_costs_in_euro_per_year: Optional[float] = None
    # subsidies as percentage of investment costs
    subsidy_as_percentage_of_investment_costs: Optional[float] = None
    #: lifetime of battery in full cycles; estimated, see
    #: https://pv-held.de/wie-lange-haelt-batteriespeicher-photovoltaik/
    lifetime_in_cycles: float = 5e3
    #: charging and discharging power in Watt. Sizable: left ``AUTO`` it is computed by
    #: :data:`INVERTER_POWER_LAW` from the resolved capacity.
    custom_pv_inverter_power_generic_in_watt: Sizable[float] = sized_field(rule=INVERTER_POWER_LAW, unit=Units.WATT)
    #: battery capacity in kWh. Sizable: left ``AUTO`` it is computed by :data:`CAPACITY_LAW`
    #: from the household's yearly electricity consumption and the arrays' peak power. Marked as the capacity field for the cost engine.
    custom_battery_capacity_generic_in_kilowatt_hour: Sizable[float] = sized_field(
        rule=CAPACITY_LAW, unit=Units.KWH, metadata={"capacity": True}
    )
    #: Where the battery stands: in the heated zone, in an unheated space or outdoors. Sizable: left ``AUTO`` it follows
    #: the building's technical room, the fact ``technical_room_location``; a file pins it for a battery that stands
    #: elsewhere, ``OUTDOORS`` for one in the garage. It decides only where the battery's losses go: bslib's losses do
    #: not depend on the temperature of the surroundings.
    installation_location: Sizable[InstallationLocation] = sized_field(
        rule=Size.TECHNICAL_ROOM_LOCATION, value_type=InstallationLocation
    )

    @preset
    @classmethod
    def preset_sized_to_pv(cls, name: str) -> "BatteryConfig":
        """The fleet's home battery, sized to the household's consumption and the PV arrays it stands beside.

        The field defaults are this battery: a single ``SG1`` lithium-ion system from the bslib
        database, first in the energy management hierarchy, starting half charged and rated for five
        thousand full cycles. What the preset does not fix is how big the device is:
        ``custom_battery_capacity_generic_in_kilowatt_hour`` and
        ``custom_pv_inverter_power_generic_in_watt`` stay ``AUTO`` so that :data:`CAPACITY_LAW`
        derives the capacity from the household's mean daily electricity and the summed peak power of
        the arrays (floored at 5 kWh and rounded to 0.5 kWh) and :data:`INVERTER_POWER_LAW` follows
        that capacity at 500 W per kWh, and an author who knows the device pins the two fields
        instead. Nor does it fix where the battery stands: ``installation_location`` stays ``AUTO``
        and follows the building's technical room.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            BatteryConfig: The preset configuration, with both power numbers and the location unsized.
        """
        return cls(component_id=ComponentID(name=name))


class BslibMeasuredIdleLosses:
    """Adapter that builds bslib's AC battery model and, for its generic system, sets the idle loss and standby draw.

    Terms: the **idle loss** is the part of the inverter's loss that does not depend on the power passing through
    (control electronics, communication, switching); bslib models the inverter loss as ``a·u² + b·u + c`` in W, with
    ``u`` the AC power as a share of the rating, and ``c`` is the idle loss. The **minimum power** is the smallest AC
    power bslib charges or discharges with; bslib sets it equal to the idle loss. The **standby draw** is the AC power
    the system takes while it neither charges nor discharges.

    bslib's generic system ``SG1`` multiplies every coefficient by the rating in kW, so its idle loss grows with the
    inverter: 18.23 W per kW charging and 19.31 W per kW discharging, 203 W and 215 W at the 11.1 kW of the sizer
    twins, and it has no standby draw. Measured inverters lose 16 to 52 W at idle whatever their rating. So this
    adapter keeps SG1's curve (its ``a`` and ``b`` terms, scaled with the rating, and its 95 % cell efficiency) and
    replaces the scaled idle loss by :attr:`IDLE_LOSS_IN_WATT`, sets both minimum powers to that idle loss and adds
    :attr:`STANDBY_POWER_EMPTY_IN_WATT` (empty) and :attr:`STANDBY_POWER_CHARGED_IN_WATT` (charged) whenever the
    battery idles. For example, a 10 kW inverter discharging 100 W takes
    about 129.7 W from the cells (77 %), where SG1 at 10 kW cannot discharge 100 W at all (its minimum is 193 W).

    How: bslib reads its parameters only from its own database by system id and takes no parameter row, so
    :meth:`ac_battery` builds bslib's ``ACBatMod`` for the system and then overwrites, for a generic system, the six
    private attributes that hold these parameters: the constant coefficients ``_AC2BAT_C_IN`` and ``_BAT2AC_C_OUT``
    (in W per kW of rating, so set to the idle loss divided by the rating in kW, which bslib multiplies back), the
    minimum powers ``_P_AC2BAT_MIN`` and ``_P_BAT2AC_MIN``, and the AC standby powers ``_P_SYS_SOC0_AC`` (empty) and
    ``_P_SYS_SOC1_AC`` (any other state). bslib's own ``simulate`` then runs unchanged. A non-generic system, such as
    S2, keeps every lab-measured parameter of its row.
    """

    #: The idle loss of the battery inverter, charging and discharging, in W, whatever its rating. HTW Berlin and aquu,
    #: Stromspeicher-Inspektion 2026 (Orth, Meissner, Weniger, March 2026), p. 22,
    #: https://solar.htw-berlin.de/wp-content/uploads/HTW-aquu-Stromspeicher-Inspektion-2026.pdf: at 100 W AC output the
    #: tested 10 kW inverters reach 66 % to 86 % and the 4.6 kW inverters 75 % to 84 %, a loss of 16 to 52 W, almost all
    #: of it idle loss (p. 18: 50 W for system B4, which loses 228 W at its full 10 kW). 30 W lies in the middle of
    #: that range; owner decision 2026-12-14.
    IDLE_LOSS_IN_WATT: ClassVar[float] = 30.0

    #: The AC power the generic system draws while idling when empty (``_P_SYS_SOC0_AC``), in W. HTW Berlin,
    #: Stromspeicher-Inspektion 2025, section 2.6, pp. 37-39,
    #: https://solar.htw-berlin.de/wp-content/uploads/HTW-Stromspeicher-Inspektion-2025.pdf: empty systems draw 2 to
    #: 64 W, on average about four times the 4 W measured when full, about 16 W. Owner decision 2026-12-16 to split
    #: empty (16 W) from charged/full (4 W) per HTW 2025 §2.6.
    STANDBY_POWER_EMPTY_IN_WATT: ClassVar[float] = 16.0

    #: The AC power the generic system draws while idling when non-empty/charged (``_P_SYS_SOC1_AC``), in W.
    #: HTW Berlin, Stromspeicher-Inspektion 2025, section 2.6, pp. 37-39 (~4 W mean when full); owner decision
    #: 2026-12-16.
    STANDBY_POWER_CHARGED_IN_WATT: ClassVar[float] = 4.0

    #: The value of bslib's ``Manufacturer (PE)`` column that marks a generic system, whose parameters scale with the
    #: rating (bslib 0.7, ``ACBatMod.__init__``).
    GENERIC_MANUFACTURER: ClassVar[str] = "Generic"

    #: The six private attributes of bslib's ``ACBatMod`` overwritten for a generic system.
    GENERIC_OVERRIDE_ATTRIBUTES: ClassVar[Tuple[str, ...]] = (
        "_AC2BAT_C_IN",
        "_BAT2AC_C_OUT",
        "_P_AC2BAT_MIN",
        "_P_BAT2AC_MIN",
        "_P_SYS_SOC0_AC",
        "_P_SYS_SOC1_AC",
    )

    @classmethod
    def system_is_generic(cls, system_id: str) -> bool:
        """Return whether a bslib system is a generic one, whose parameters bslib scales with the rating, e.g. SG1."""
        return bool(bsl.load_parameters(system_id)["Manufacturer (PE)"] == cls.GENERIC_MANUFACTURER)

    @classmethod
    def ac_battery_with_genericity(
        cls, *, system_id: str, inverter_power_in_watt: float, capacity_in_kilowatt_hour: float
    ) -> Tuple[bsl.ACBatMod, bool]:
        """Return ``(battery, is_generic)`` so callers do not re-parse bslib's CSV database."""
        is_generic = cls.system_is_generic(system_id)
        if is_generic and not inverter_power_in_watt > 0.0:
            raise ValueError(
                f"Generic bslib system {system_id!r} requires a finite positive inverter_power_in_watt, "
                f"got {inverter_power_in_watt!r}."
            )
        battery = bsl.ACBatMod(
            system_id=system_id, p_inv_custom=inverter_power_in_watt, e_bat_custom=capacity_in_kilowatt_hour
        )
        if not is_generic:
            return battery, False
        missing = [attr for attr in cls.GENERIC_OVERRIDE_ATTRIBUTES if not hasattr(battery, attr)]
        if missing:
            raise RuntimeError(
                f"bslib ACBatMod is missing expected private attribute(s) {missing}; "
                "refusing silent no-op override."
            )
        idle_loss_in_watt_per_kilowatt_of_rating = cls.IDLE_LOSS_IN_WATT / (inverter_power_in_watt / 1000.0)
        # bslib keeps its parameters only as private attributes and takes no parameter row of its own.
        # pylint: disable=protected-access
        battery._AC2BAT_C_IN = idle_loss_in_watt_per_kilowatt_of_rating
        battery._BAT2AC_C_OUT = idle_loss_in_watt_per_kilowatt_of_rating
        battery._P_AC2BAT_MIN = cls.IDLE_LOSS_IN_WATT
        battery._P_BAT2AC_MIN = cls.IDLE_LOSS_IN_WATT
        battery._P_SYS_SOC0_AC = cls.STANDBY_POWER_EMPTY_IN_WATT
        battery._P_SYS_SOC1_AC = cls.STANDBY_POWER_CHARGED_IN_WATT
        # pylint: enable=protected-access
        return battery, True

    @classmethod
    def ac_battery(cls, *, system_id: str, inverter_power_in_watt: float, capacity_in_kilowatt_hour: float) -> bsl.ACBatMod:
        """Return bslib's AC battery model for a system, with the measured idle loss and standby draw if it is generic.

        For a generic system the constant loss coefficients become the idle loss divided by the rating in kW, so that
        bslib's own scaling gives :attr:`IDLE_LOSS_IN_WATT`; the minimum powers become that idle loss and the AC
        standby powers become :attr:`STANDBY_POWER_EMPTY_IN_WATT` (empty) and :attr:`STANDBY_POWER_CHARGED_IN_WATT`
        (charged). For example, SG1 with 10 kWh and 5 kW gets a constant coefficient of 6 W per kW, a minimum charging
        power of 30 W instead of 91.15 W, and a 16 W (empty) / 4 W (charged) standby draw.

        Args:
            system_id: The bslib system, e.g. ``"SG1"``.
            inverter_power_in_watt: The rated AC power of a generic system's inverter, in W; above 0.
            capacity_in_kilowatt_hour: The usable capacity of a generic system, in kWh.

        Returns:
            The bslib model, ready to simulate.
        """
        battery, _ = cls.ac_battery_with_genericity(
            system_id=system_id,
            inverter_power_in_watt=inverter_power_in_watt,
            capacity_in_kilowatt_hour=capacity_in_kilowatt_hour,
        )
        return battery


@dataclass(frozen=True)
class BslibChargingParameters:
    """The parameters of a bslib battery that bound how much it can charge in one step.

    Adapter for the bslib library: bslib publishes no accessor for its capacity, its rated and minimum charging
    powers or its recharge threshold, so :meth:`of_battery` reads them from the private attributes of its
    ``ACBatMod`` alongside :class:`BslibDischargingParameters`. For example, the generic system ``SG1`` with 11.1 kWh and an 11.1 kW inverter,
    built by :meth:`BslibMeasuredIdleLosses.ac_battery`, gives a capacity of 11,100 Wh, a rated charging power of
    11,100 W, a minimum charging power of 30 W (the idle loss) and a recharge threshold of 0.98.

    The bounds describe the generic system exactly: it has no peripheral consumption and no stationary deviation of
    the charging power, and its standby draw applies only in a step in which it does not charge. A system with
    either of the first two takes a few watts more or less than :meth:`Battery.maximum_charging_power_in_watt` says.
    """

    #: The usable capacity, in Wh.
    capacity_in_watt_hour: float
    #: The rated AC charging power of the converter, in W.
    rated_charging_power_in_watt: float
    #: The smallest AC power the converter charges with, in W; bslib charges nothing at or below it.
    minimum_charging_power_in_watt: float
    #: The state of charge, dimensionless between 0 and 1, the battery must fall below before it charges again once
    #: bslib's recharge hysteresis has been set, which happens only when the state of charge passes 1 (see
    #: :meth:`recharging_is_blocked`).
    recharge_threshold_state_of_charge: float

    def __post_init__(self) -> None:
        """Refuse a parameter that is not a finite number of at least 0, or a recharge threshold above 1.

        bslib describes some systems only partly: the DC-coupled systems ``S3`` and ``S4`` give NaN rated and minimum
        charging powers, and ``INV1`` also a NaN capacity. A NaN bound would reach the energy manager as the battery's
        published charging power and fail there in the first step; refusing it here fails the battery's construction
        instead, with the field that is wrong. For example, SG1 with 10 kWh and 5 kW (10,000 Wh, 5,000 W, 30 W,
        0.98) is accepted; a NaN minimum charging power, a capacity of -1 Wh or a recharge threshold of 1.5 is
        refused. The recharge threshold is a state of charge, so it must also be at most 1: above 1, a battery whose
        recharge hysteresis is set would be let charge past full.

        Raises:
            ValueError: If any field is not finite or is below 0, or the recharge threshold is above 1.
        """
        if not math.isfinite(self.capacity_in_watt_hour) or self.capacity_in_watt_hour <= 0.0:
            raise ValueError(
                "The bslib battery's capacity_in_watt_hour must be a finite number above 0, got "
                f"{self.capacity_in_watt_hour!r}: the battery's charging limits are computed from it."
            )
        for field_name, value in (
            ("rated_charging_power_in_watt", self.rated_charging_power_in_watt),
            ("minimum_charging_power_in_watt", self.minimum_charging_power_in_watt),
            ("recharge_threshold_state_of_charge", self.recharge_threshold_state_of_charge),
        ):
            if not math.isfinite(value) or value < 0.0:
                raise ValueError(
                    f"The bslib battery's {field_name} must be a finite number of at least 0, got {value!r}: the "
                    "battery's charging limits are computed from it."
                )
        if self.recharge_threshold_state_of_charge > 1.0:
            raise ValueError(
                "The bslib battery's recharge_threshold_state_of_charge must be a state of charge of at most 1, got "
                f"{self.recharge_threshold_state_of_charge!r}."
            )

    @classmethod
    def of_battery(cls, battery: bsl.ACBatMod, *, system_id: str) -> "BslibChargingParameters":
        """Return the charging parameters of a bslib battery, read from its private attributes.

        Args:
            battery: The bslib battery model.
            system_id: The bslib system the model was built for, e.g. ``"SG1"``; it names the system in a refusal.

        Returns:
            Its charging parameters.

        Raises:
            ValueError: If bslib gives a parameter that is not a finite number of at least 0 for this system, as it
                does for the DC-coupled systems ``S3``, ``S4`` and ``INV1``.
        """
        # bslib keeps these only as private attributes and has no accessor for them.
        # pylint: disable=protected-access
        capacity_in_watt_hour = float(battery._E_BAT)
        rated_charging_power_in_watt = float(battery._P_AC2BAT_IN)
        minimum_charging_power_in_watt = float(battery._P_AC2BAT_MIN)
        recharge_threshold_state_of_charge = float(battery._SOC_THRESHOLD)
        # pylint: enable=protected-access
        try:
            return cls(
                capacity_in_watt_hour=capacity_in_watt_hour,
                rated_charging_power_in_watt=rated_charging_power_in_watt,
                minimum_charging_power_in_watt=minimum_charging_power_in_watt,
                recharge_threshold_state_of_charge=recharge_threshold_state_of_charge,
            )
        except ValueError as error:
            raise ValueError(
                f"The bslib system {system_id!r} cannot be simulated as an AC-coupled battery: {error}"
            ) from error

    @staticmethod
    def recharging_is_blocked(battery: bsl.ACBatMod) -> bool:
        """Return whether a bslib battery waits, after its last simulated step, to fall below its recharge threshold.

        bslib sets this flag only when a step ends with a state of charge above 1, and clears it when the state of
        charge falls below the recharge threshold; while it is set, the battery does not charge. The battery never
        passes 1: bslib caps the AC power at what fills the battery (``avoid_overcharging``), and the minimum charging
        power stops it at about 0.99985 (SG1, 60 s steps). So for SG1 and S2 the flag stays False, and the battery
        reads it only as a defensive half of the adapter, in case a bslib system or version sets it.

        Args:
            battery: The bslib battery model, after a call of its ``simulate``.

        Returns:
            Whether the recharge hysteresis blocks charging.
        """
        return bool(battery._threshold)  # pylint: disable=protected-access  # bslib has no accessor


@dataclass(frozen=True)
class BslibDischargingParameters:
    """The parameters of a bslib battery that bound how much it can discharge in one step without going below empty.

    bslib caps a discharge at 90 % of the stored energy on the AC side only; its inverter loss then takes the cells
    below 0 when little is left (SG1 with 10 kWh at 900 s reached a state of charge of -0.00225). Below 0, bslib
    turns a deficit into a small charge from the grid. The battery therefore caps the DC withdrawal itself
    (:meth:`Battery.largest_discharging_power_in_watt`), from these parameters, which :meth:`of_battery` reads from the
    private attributes of bslib's ``ACBatMod``.

    The discharge loss is ``quadratic * p**2 + linear * p + constant`` in W, with ``p`` the AC power in W: bslib's
    coefficients ``a``, ``b`` and ``c`` over the share ``p / rating`` of the rating, multiplied by the rating in kW for
    a generic system. For example, SG1 with a 5 kW inverter and the 30 W idle loss has a quadratic coefficient of
    37.57 * 5 / 5000**2 = 7.514e-6 per W, a linear one of -3.56 * 5 / 5000 = -0.00356 and a constant of 30 W.
    """

    #: The usable capacity, in Wh.
    capacity_in_watt_hour: float
    #: The discharge loss's coefficient of the squared AC power, in 1/W.
    quadratic_loss_coefficient_per_watt: float
    #: The discharge loss's coefficient of the AC power, dimensionless.
    linear_loss_coefficient: float
    #: The discharge loss's constant term, the idle loss, in W.
    constant_loss_in_watt: float
    #: The cells' efficiency of a full cycle, dimensionless; bslib takes its square root each way.
    cell_round_trip_efficiency: float
    #: The AC power the battery's other components draw in every step, which bslib subtracts from the set point, in W.
    peripheral_power_in_watt: float

    def __post_init__(self) -> None:
        """Refuse parameters for which the largest discharge has no meaning: not finite, or a loss that falls with power.

        Raises:
            ValueError: If a parameter is not finite, the capacity or the cell efficiency is not above 0, the cell
                efficiency is above 1, the quadratic coefficient is negative, or the loss falls faster than the power
                rises (a linear coefficient at or below -1).
        """
        values = dataclasses.asdict(self)
        not_finite = [name for name, value in values.items() if not math.isfinite(value)]
        if not_finite:
            raise ValueError(f"The bslib battery's discharging parameters {not_finite} must be finite, got {values}.")
        if not (self.capacity_in_watt_hour > 0.0 and 0.0 < self.cell_round_trip_efficiency <= 1.0):
            raise ValueError(f"The bslib battery needs a capacity above 0 and a cell efficiency in (0, 1], got {values}.")
        if self.quadratic_loss_coefficient_per_watt < 0.0 or self.linear_loss_coefficient <= -1.0:
            raise ValueError(f"The bslib battery's discharge loss must not fall as the power rises, got {values}.")

    @classmethod
    def of_battery(cls, battery: bsl.ACBatMod, *, is_generic: bool) -> "BslibDischargingParameters":
        """Return the discharging parameters of a bslib battery, read from its private attributes.

        Args:
            battery: The bslib battery model.
            is_generic: Whether the system is one of bslib's generic ones, whose loss coefficients are per kW of rating.

        Returns:
            Its discharging parameters.
        """
        # bslib keeps these only as private attributes and has no accessor for them.
        # pylint: disable=protected-access
        rating_in_watt = float(battery._P_BAT2AC_OUT)
        scale = rating_in_watt / 1000.0 if is_generic else 1.0
        return cls(
            capacity_in_watt_hour=float(battery._E_BAT),
            quadratic_loss_coefficient_per_watt=float(battery._BAT2AC_A_OUT) * scale / rating_in_watt**2,
            linear_loss_coefficient=float(battery._BAT2AC_B_OUT) * scale / rating_in_watt,
            constant_loss_in_watt=float(battery._BAT2AC_C_OUT) * scale,
            cell_round_trip_efficiency=float(battery._ETA_BAT),
            peripheral_power_in_watt=float(battery._P_PERI_AC),
        )
        # pylint: enable=protected-access


class Battery(PhysicsComponent):
    """Battery class.

    Simulate state of charge and realized power of a ac coupled battery
    storage system with the bslib library. Relevant simulation parameters
    are loaded within the init for a specific or generic battery type.

    Components to connect to:
    (1) BatteryController, its L1 controller, which commands :attr:`LoadingPowerInput`

    The battery's losses, its inverter's and its cells', go where it stands (owner decision D-h of
    ``roadmap/device_location_spec.md``): it publishes their sum on one of two fixed outputs,
    :attr:`HeatToHeatedZoneInWatt`, room heat the building takes in as an internal gain (``PRODUCTION`` of
    ``ROOM_HEAT``), when it stands in the heated zone, and :attr:`HeatLossInWatt`, a ``LOSS`` of electricity that leaves
    the house, when it stands in an unheated space or outdoors; the other is 0 in every step. Its
    :attr:`InverterLossInWatt` and :attr:`CellLossInWatt` keep telling which loss is which, without a port. The battery
    reads no temperature: bslib's losses do not depend on it.

    While it neither charges nor discharges, the battery draws its standby power from the house
    (:attr:`BslibMeasuredIdleLosses.STANDBY_POWER_IN_WATT` for the generic system). The draw enters through the same
    port as the charging, :attr:`ChargingPower`, which is everything the battery takes from the house, and leaves as
    released heat; :attr:`StandbyPowerInWatt` tells which part of it is standby, without a port, the way
    :attr:`InverterLossInWatt` tells which part of the heat is the inverter's. So the energy manager, which reads
    :attr:`AcBatteryPowerUsed`, and the meter, which reads the ports, book the same flows. The KPIs take the standby
    out of the battery's charging and count it with the house's consumption (``STANDBY_CONSUMPTION``), so the
    building's battery KPIs give the round trip without standby, and the battery reports the standby energy on its
    own.
    """

    # Lifecycle cost engine declaration (roadmap/cost_spec.md §9.2).
    cost_relevance = CostRelevance.PRICED

    #: Seconds in an hour, in s. Source: the SI standard defines 1 h = 3600 s (BIPM SI Brochure,
    #: 9th ed., Table 3). It converts between energy in Wh and power over a step in s.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0

    #: The share of the stored energy a discharge may not take, dimensionless: 1e-9, about 10^7 times the rounding of a
    #: float, so that the rounding of bslib's arithmetic cannot leave the cells at -1e-16 after a discharge that is
    #: capped at exactly what they hold (:meth:`largest_discharging_power_in_watt`). It is 0.01 Wh of 10 MWh.
    DISCHARGE_ROUNDING_MARGIN: ClassVar[float] = 1e-9

    #: The state of charge before the first step, dimensionless between 0 and 1: a half-charged battery. A run
    #: that starts on an empty battery cannot discharge on its first night and one that starts full cannot store
    #: its first day's PV surplus; half charged, the battery can do either from the first step. Source: owner's
    #: request of 2026-10-14 (decided 2026-10-15, bead ``hisim-component-physics-4g9.64``), every storage starts
    #: about half charged. Neither the "Battery losses" KPI nor the battery's OPEX counts the
    #: energy it holds at the start as a loss: both subtract the change of the stored energy from the charged
    #: minus the discharged energy.
    INITIAL_STATE_OF_CHARGE: ClassVar[float] = 0.5

    #: The name of the KPI of the energy the battery drew while it idled, in kWh.
    STANDBY_ENERGY_KPI: ClassVar[str] = "Battery standby energy"

    # Inputs
    LoadingPowerInput = "LoadingPowerInput"  # W

    # Outputs
    AcBatteryPowerUsed = "AcBatteryPowerUsed"  # W
    #: The AC power the battery draws from the house while it idles, in W; a part of :attr:`ChargingPower`.
    StandbyPowerInWatt = "StandbyPowerInWatt"
    DcBatteryPowerUsed = "DcBatteryPowerUsed"  # W
    StateOfCharge = "StateOfCharge"  # [0..1]
    ChargingPower = "ChargingPower"
    DischargingPower = "DischargingPower"
    MaximumChargingPowerInWatt = "MaximumChargingPowerInWatt"
    MinimumChargingPowerInWatt = "MinimumChargingPowerInWatt"
    #: The increase of the energy stored in the cells over the step, in Wh; negative while the battery discharges.
    StoredEnergyIncreaseInWattHour = "StoredEnergyIncreaseInWattHour"
    #: The inverter's loss over the step, in W: the charging or discharging AC power minus the DC power.
    InverterLossInWatt = "InverterLossInWatt"
    #: The cells' loss over the step, in W: the DC power minus the stored energy's increase divided by the step's
    #: duration.
    CellLossInWatt = "CellLossInWatt"
    #: The heat the battery releases into the building's heated zone, in W: the sum of its inverter's and its cells'
    #: loss and its standby draw when it stands in the heated zone, 0 elsewhere.
    HeatToHeatedZoneInWatt = "HeatToHeatedZoneInWatt"
    #: The heat the battery loses out of the house, in W: the sum of its inverter's and its cells' loss and its standby
    #: draw when it stands in an unheated space or outdoors, 0 in the heated zone.
    HeatLossInWatt = "HeatLossInWatt"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: BatteryConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ):
        """Loads the parameters of the specified battery storage.

        Raises:
            ValueError: If the capacity or the inverter power is not finite or not above 0
                (:meth:`refuse_an_impossible_size`), or if bslib gives a charging parameter that is not a finite
                number of at least 0 for the system (:meth:`BslibChargingParameters.of_battery`).
        """
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.battery_config = config

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        self.source_weight = self.battery_config.source_weight

        self.system_id = self.battery_config.system_id
        #: Where the battery stands, which decides where its losses go.
        self.installation_location: InstallationLocation = concrete(self.battery_config.installation_location)

        (
            self.custom_battery_capacity_generic_in_kilowatt_hour,
            self.custom_pv_inverter_power_generic_in_watt,
        ) = self.refuse_an_impossible_size(self.battery_config)

        # Component has states
        self.state = BatteryState(state_of_charge=self.INITIAL_STATE_OF_CHARGE)
        self.previous_state = self.state.clone()

        # bslib's model of the system, with the measured idle loss and standby draw for the generic system
        self.ac_coupled_battery_object, is_generic = BslibMeasuredIdleLosses.ac_battery_with_genericity(
            system_id=self.system_id,
            inverter_power_in_watt=self.custom_pv_inverter_power_generic_in_watt,
            capacity_in_kilowatt_hour=self.custom_battery_capacity_generic_in_kilowatt_hour,
        )
        self.charging_parameters = BslibChargingParameters.of_battery(
            self.ac_coupled_battery_object, system_id=self.system_id
        )
        self.discharging_parameters = BslibDischargingParameters.of_battery(
            self.ac_coupled_battery_object, is_generic=is_generic
        )

        # Define component inputs
        self.loading_power_input_channel: ComponentInput = self.add_input(
            object_name=self.component_name,
            field_name=self.LoadingPowerInput,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            mandatory=True,
        )
        self.add_default_connections(self.get_default_connections_from_battery_controller())

        # Define component outputs
        self.ac_battery_power_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.AcBatteryPowerUsed,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            postprocessing_flag=[InandOutputType.CHARGE_DISCHARGE, ComponentType.BATTERY],
            output_description=(
                "The whole AC power at the battery's connection, in W: positive while it charges or idles, negative "
                f"while it discharges; its {self.StandbyPowerInWatt} included. The energy manager reads it as the "
                f"battery's realized power; the battery KPIs, economics energy balance, and cycle aging read it "
                f"less {self.StandbyPowerInWatt}, while OPEX loss pricing includes standby."
            ),
        )
        self.dc_battery_power_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DcBatteryPowerUsed,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=f"here a description for {self.DcBatteryPowerUsed} will follow.",
        )

        self.state_of_charge_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.StateOfCharge,
            load_type=LoadTypes.ANY,
            unit=Units.ANY,
            postprocessing_flag=[InandOutputType.STORAGE_CONTENT],
            output_description=f"here a description for {self.StateOfCharge} will follow.",
        )
        self.charging_power_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.ChargingPower,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=(
                "The AC power the battery takes from the house, in W: its charging power, or its standby draw "
                f"({self.StandbyPowerInWatt}) while it idles; 0 while it discharges."
            ),
            # the electricity meter reads this port, and the discharging port below, by their roles
            energy_port=EnergyPort(EnergyRole.CONSUMPTION, EnergyBalanceCarrier.ELECTRICITY),
        )

        self.discharging_power_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.DischargingPower,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=f"here a description for {self.DischargingPower} will follow.",
            energy_port=EnergyPort(EnergyRole.PRODUCTION, EnergyBalanceCarrier.ELECTRICITY, negated=True),
        )
        self.standby_power_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.StandbyPowerInWatt,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            # the KPIs take it out of the charging of AcBatteryPowerUsed and count it as consumption
            postprocessing_flag=[InandOutputType.STANDBY_CONSUMPTION, ComponentType.BATTERY],
            output_description=(
                f"The part of {self.ChargingPower} the battery draws from the house while it neither charges nor "
                f"discharges, in W; 0 while it runs. Its energy ends as heat, in {self.HeatToHeatedZoneInWatt} or "
                f"{self.HeatLossInWatt}."
            ),
        )
        self.maximum_charging_power_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.MaximumChargingPowerInWatt,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=(
                "The largest AC power the battery can take in this step, from its state at the step's start, in W; "
                "zero or positive. Zero while it is full, while it waits to fall below its recharge threshold, and "
                "while what it could take is not above its minimum charging power."
            ),
        )
        self.minimum_charging_power_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.MinimumChargingPowerInWatt,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=(
                "The smallest AC power the battery charges with, in W; positive. An offer at or below it is not taken."
            ),
        )
        self.stored_energy_increase_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.StoredEnergyIncreaseInWattHour,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT_HOUR,
            postprocessing_flag=[InandOutputType.STORED_ENERGY_INCREASE, ComponentType.BATTERY],
            output_description=(
                "The increase of the energy stored in the cells over the step, in Wh: the change of the state of "
                "charge times the capacity, negative while the battery discharges. Summed over the run it is the "
                "stored energy at the end minus the stored energy at the start, which the battery's losses subtract."
            ),
            energy_port=EnergyPort(EnergyRole.STORED_CHANGE, EnergyBalanceCarrier.ELECTRICITY),
        )
        # bslib is a black box that publishes three numbers: the AC power, the DC power and the state of charge.
        # The two losses are their differences, so the energy balance checks that the published flows agree with
        # each other (complete Sankey spec, §5.3), not bslib's physics. The two loss outputs tell which loss is which
        # and carry no port; the two released-heat outputs below carry their sum, plus the standby draw, to where the
        # battery stands.
        self.inverter_loss_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.InverterLossInWatt,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=(
                "The inverter's loss over the step, in W: the charging or discharging AC power, without the standby "
                "draw, minus the DC power. While the battery charges the inverter takes more AC than it gives the cells, while it "
                f"discharges it gives less AC than it takes from them. Its energy leaves the battery through "
                f"{self.HeatToHeatedZoneInWatt} or {self.HeatLossInWatt}, which carry the sum of the losses."
            ),
        )
        self.cell_loss_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.CellLossInWatt,
            load_type=LoadTypes.ELECTRICITY,
            unit=Units.WATT,
            output_description=(
                "The cells' loss over the step, in W: the DC power minus the stored energy's increase divided by the "
                f"step's duration. Its energy leaves the battery through {self.HeatToHeatedZoneInWatt} or "
                f"{self.HeatLossInWatt}, which carry the sum of the losses."
            ),
        )
        losses = (
            f"The battery's losses, in W: its {self.InverterLossInWatt}, its {self.CellLossInWatt} and its "
            f"{self.StandbyPowerInWatt}, which end as heat where it stands."
        )
        self.heat_to_heated_zone_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.HeatToHeatedZoneInWatt,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description=(
                f"{losses} It carries the number when the battery stands in the heated zone, where the heat enters the "
                "building as an internal gain (PRODUCTION of ROOM_HEAT, read by the building), and is 0 in every step "
                "elsewhere."
            ),
            energy_port=EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE,
        )
        self.heat_loss_channel: ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.HeatLossInWatt,
            load_type=LoadTypes.HEATING,
            unit=Units.WATT,
            output_description=(
                f"{losses} It carries the number when the battery stands in an unheated space or outdoors, where the "
                "heat leaves the house (a LOSS of electricity: the building counts an unheated space as outside its "
                "envelope, and nothing brings the heat back), and is 0 in every step in the heated zone."
            ),
            energy_port=EnergyPort(EnergyRole.LOSS, EnergyBalanceCarrier.ELECTRICITY),
        )

    @staticmethod
    def get_default_connections_from_battery_controller() -> List[ComponentConnection]:
        """Return the one connection that lets the battery's L1 controller command its power.

        The battery is physics and takes no decision of its own; its set point comes from the L1 controller that
        reads the energy manager's offer. A system without a controller leaves this default unmatched, so the
        battery's mandatory input has to be wired explicitly or the build is refused.

        Returns:
            The connection from the controller's set-point output to :attr:`LoadingPowerInput`.
        """
        return [
            ComponentConnection(
                Battery.LoadingPowerInput,
                BatteryController.get_classname(),
                BatteryController.LoadingPowerSetpointInWatt,
            )
        ]

    def i_save_state(self) -> None:
        """Saves the state."""
        self.previous_state = self.state.clone()

    def i_restore_state(self) -> None:
        """Restores the state."""
        self.state = self.previous_state.clone()

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublechecks."""
        pass

    def i_prepare_simulation(self) -> None:
        """Prepares the simulation."""
        pass

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulates the component."""
        # Parameters
        time_increment_in_seconds = self.my_simulation_parameters.seconds_per_timestep

        # The limits come from the state at the step's start, so they do not depend on this pass's set point.
        stsv.set_output_value(
            self.maximum_charging_power_channel,
            self.maximum_charging_power_in_watt(
                self.charging_parameters,
                state_of_charge=self.state.state_of_charge,
                recharging_is_blocked=self.state.recharging_is_blocked,
                seconds_per_timestep=time_increment_in_seconds,
            ),
        )
        stsv.set_output_value(self.minimum_charging_power_channel, self.charging_parameters.minimum_charging_power_in_watt)

        # Load input values. A discharge is capped at what the cells hold, from the state at the step's start; bslib adds
        # its peripheral draw to the discharge after this cap, so the cap leaves room for it.
        state_of_charge = self.state.state_of_charge
        set_point_for_ac_battery_power_in_watt = max(
            stsv.get_input_value(self.loading_power_input_channel),
            self.discharging_parameters.peripheral_power_in_watt
            - self.largest_discharging_power_in_watt(
                self.discharging_parameters, state_of_charge=state_of_charge, seconds_per_timestep=time_increment_in_seconds
            ),
        )

        # Simulate on timestep.
        # The bslib simulation returns how much of loading power input was actually used
        # for charging and discharging and the resulting state of charge.
        (
            ac_battery_power_used_for_charging_or_discharging_in_watt,
            dc_battery_power_used_for_charging_or_discharging_in_watt,
            state_of_charge,
        ) = self.ac_coupled_battery_object.simulate(
            p_load=set_point_for_ac_battery_power_in_watt,
            soc=state_of_charge,
            dt=time_increment_in_seconds,
        )

        if state_of_charge < 0.0:
            # Tested systems with a non-zero DC standby draw (_P_SYS_SOC1_DC, e.g. S2 at 0.1 W) can drain
            # a tiny residual cell charge past 0 while idling. Clamp that standby micro-drain at empty so
            # SOC stays non-negative and energy closes; refuse any genuine discharge below empty.
            if (
                dc_battery_power_used_for_charging_or_discharging_in_watt
                < 0.0
                < ac_battery_power_used_for_charging_or_discharging_in_watt
            ):
                state_of_charge = 0.0
                dc_battery_power_used_for_charging_or_discharging_in_watt = -(
                    self.state.state_of_charge
                    * self.charging_parameters.capacity_in_watt_hour
                    * math.sqrt(self.discharging_parameters.cell_round_trip_efficiency)
                    * self.SECONDS_PER_HOUR
                    / time_increment_in_seconds
                )
            else:
                raise ValueError(
                    f"Battery {self.component_name} discharged below empty: state_of_charge={state_of_charge}."
                )

        # bslib returns the standby draw as AC power in a step in which it neither charges nor discharges
        standby_power_in_watt = self.standby_power_in_watt(
            ac_power_in_watt=ac_battery_power_used_for_charging_or_discharging_in_watt,
            dc_power_in_watt=dc_battery_power_used_for_charging_or_discharging_in_watt,
        )

        # write values for output time series
        stsv.set_output_value(self.ac_battery_power_channel, ac_battery_power_used_for_charging_or_discharging_in_watt)
        stsv.set_output_value(self.standby_power_channel, standby_power_in_watt)
        stsv.set_output_value(self.dc_battery_power_channel, dc_battery_power_used_for_charging_or_discharging_in_watt)
        stsv.set_output_value(self.state_of_charge_channel, state_of_charge)
        stored_energy_increase_in_watt_hour = (
            state_of_charge - self.state.state_of_charge
        ) * self.charging_parameters.capacity_in_watt_hour
        stsv.set_output_value(self.stored_energy_increase_channel, stored_energy_increase_in_watt_hour)
        inverter_loss_in_watt, cell_loss_in_watt = self.losses_in_watt(
            ac_power_in_watt=ac_battery_power_used_for_charging_or_discharging_in_watt - standby_power_in_watt,
            dc_power_in_watt=dc_battery_power_used_for_charging_or_discharging_in_watt,
            stored_energy_increase_in_watt_hour=stored_energy_increase_in_watt_hour,
            seconds_per_timestep=time_increment_in_seconds,
        )
        stsv.set_output_value(self.inverter_loss_channel, inverter_loss_in_watt)
        stsv.set_output_value(self.cell_loss_channel, cell_loss_in_watt)
        heat_to_heated_zone_in_watt, heat_loss_in_watt = self.released_heat_in_watt(
            self.installation_location, inverter_loss_in_watt + cell_loss_in_watt + standby_power_in_watt
        )
        stsv.set_output_value(self.heat_to_heated_zone_channel, heat_to_heated_zone_in_watt)
        stsv.set_output_value(self.heat_loss_channel, heat_loss_in_watt)
        # the charging port carries everything the battery takes from the house, the standby draw included
        stsv.set_output_value(self.charging_power_channel, max(ac_battery_power_used_for_charging_or_discharging_in_watt, 0.0))
        stsv.set_output_value(self.discharging_power_channel, min(ac_battery_power_used_for_charging_or_discharging_in_watt, 0.0))

        # write values to state
        self.state = BatteryState(
            state_of_charge=state_of_charge,
            recharging_is_blocked=BslibChargingParameters.recharging_is_blocked(self.ac_coupled_battery_object),
        )

    @classmethod
    def losses_in_watt(
        cls,
        *,
        ac_power_in_watt: float,
        dc_power_in_watt: float,
        stored_energy_increase_in_watt_hour: float,
        seconds_per_timestep: float,
    ) -> Tuple[float, float]:
        """Return the inverter's and the cells' loss of one step from the three numbers bslib publishes, in W.

        The inverter loss is the AC power minus the DC power and the cell loss the DC power minus the stored
        energy's increase divided by the step's duration (complete Sankey spec, §5.3). Charging and discharging power, both losses and
        the stored change then close the battery's balance by construction, so the balance check proves that the
        published flows agree with each other in sign and unit. For example, a step of one hour charging with
        1000 W AC, 950 W DC and 930 Wh more in the cells loses 50 W in the inverter and 20 W in the cells; one
        discharging with -1000 W AC, -1060 W DC and 1080 Wh less in the cells loses 60 W and 20 W.

        Args:
            ac_power_in_watt: The AC power the battery charged or discharged with, without its standby draw, in W;
                positive while it charges.
            dc_power_in_watt: The DC power at the cells, in W; positive while they charge.
            stored_energy_increase_in_watt_hour: The increase of the energy stored in the cells over the step, in Wh.
            seconds_per_timestep: The step's duration, in s.

        Returns:
            The inverter loss and the cell loss, in W.
        """
        stored_energy_increase_in_watt = (
            stored_energy_increase_in_watt_hour * cls.SECONDS_PER_HOUR / seconds_per_timestep
        )
        return ac_power_in_watt - dc_power_in_watt, dc_power_in_watt - stored_energy_increase_in_watt

    @staticmethod
    def standby_power_in_watt(*, ac_power_in_watt: float, dc_power_in_watt: float) -> float:
        """Return the AC power a bslib battery drew for standby in one step, from the AC and DC power it returned, in W.

        bslib runs a step in standby when it neither charges nor discharges: it then returns the standby draw as a
        positive AC power and a DC power of 0, or below 0 for a system whose battery management takes power from the
        cells. A charging step always moves DC power into the cells (bslib switches to standby when its loss would
        take all of the AC power), and a discharging step has a negative AC power. So a positive AC power with a DC
        power of at most 0 is a standby draw. For example, ``(16.0, 0.0)`` gives 16 W, ``(14.9, -0.1)`` (bslib's S2
        when full) gives 14.9 W, and ``(1000.0, 950.0)`` or ``(-1000.0, -1060.0)`` gives 0 W.

        Args:
            ac_power_in_watt: The AC power bslib returned for the step, in W; positive into the battery.
            dc_power_in_watt: The DC power at the cells bslib returned for the step, in W; positive into the cells.

        Returns:
            The standby draw, in W; 0 in a step in which the battery charges or discharges.
        """
        if dc_power_in_watt <= 0.0 < ac_power_in_watt:
            return ac_power_in_watt
        return 0.0

    @staticmethod
    def released_heat_in_watt(
        installation_location: InstallationLocation, losses_in_watt: float
    ) -> Tuple[float, float]:
        """Return the battery's two released-heat outputs of one step: into the heated zone, and out of the house, in W.

        The location fills one of them with the battery's losses, its standby draw included, and leaves the other 0
        (:attr:`hisim.loadtypes.InstallationLocation.releases_into_heated_zone`). For example, 80 W of losses give
        ``(80.0, 0.0)`` in the heated zone and ``(0.0, 80.0)`` in an unheated space or outdoors. Two fixed outputs,
        rather than one whose port follows the location, keep the battery's wiring the same in every house (owner
        decision D-h of ``roadmap/device_location_spec.md``).

        Args:
            installation_location: Where the battery stands.
            losses_in_watt: The sum of the inverter's and the cells' loss and the standby draw of the step, in W.

        Returns:
            The values of :attr:`HeatToHeatedZoneInWatt` and :attr:`HeatLossInWatt`, in W.
        """
        if installation_location.releases_into_heated_zone:
            return losses_in_watt, 0.0
        return 0.0, losses_in_watt

    @staticmethod
    def refuse_an_impossible_size(config: BatteryConfig) -> Tuple[float, float]:
        """Return the battery's capacity and inverter power, refusing either if it is not finite or not above 0.

        Both fields have sizing laws from the household and PV facts, but a size stated in a configuration replaces
        the law, so nothing else checks it. bslib's generic systems take both numbers as they are: with a capacity of
        0 kWh the first step divides by zero, with an inverter power of 0 W the battery never charges or
        discharges, and with -5000 W it charges 5000 W when offered 3000 W. For example, 10 kWh with 5000 W
        returns ``(10.0, 5000.0)``; 0 kWh, -5000 W or a NaN capacity is refused.

        The check covers every bslib system. A non-generic system takes both sizes from bslib's database, but its
        capacity still prices the battery and counts its cycles. Its inverter power is read by nothing, and it is
        refused all the same, so that one rule holds for the field whatever the system.

        There is no upper bound: bslib's generic systems scale linearly with both numbers, and no datasheet limit
        applies to a configured battery of unknown make.

        Args:
            config: The battery's configuration, with both sizes resolved.

        Returns:
            Tuple[float, float]: The capacity in kWh and the inverter power in W, unchanged.

        Raises:
            ValueError: If the capacity or the inverter power is not finite or is at or below 0.
        """
        capacity_in_kilowatt_hour = concrete(config.custom_battery_capacity_generic_in_kilowatt_hour)
        inverter_power_in_watt = concrete(config.custom_pv_inverter_power_generic_in_watt)
        for field_name, value, unit in (
            ("custom_battery_capacity_generic_in_kilowatt_hour", capacity_in_kilowatt_hour, "kWh"),
            ("custom_pv_inverter_power_generic_in_watt", inverter_power_in_watt, "W"),
        ):
            if not (math.isfinite(value) and value > 0.0):
                raise ValueError(
                    f"{config.component_id.name}: the bslib battery's {field_name} must be a finite number above "
                    f"0 {unit}, got {value!r} {unit}: bslib sizes the battery from it."
                )
        return capacity_in_kilowatt_hour, inverter_power_in_watt

    @staticmethod
    def maximum_charging_power_in_watt(
        parameters: BslibChargingParameters, *, state_of_charge: float, recharging_is_blocked: bool, seconds_per_timestep: int
    ) -> float:
        """Return the largest AC power a bslib battery takes in one step, from its state at the step's start, in W.

        The battery charges only while its state of charge lies below 1, or below the recharge threshold while the
        recharge hysteresis blocks it. It then takes at most its rated charging power and at most the power that
        fills its remaining capacity within the step. For example, 11,100 Wh at a state of charge of 0.999 leave
        11.1 Wh, which fill within a 60 s step at 666 W; at 0.5 the rated 11,100 W bound it.

        bslib charges nothing with a power at or below its minimum charging power
        (:attr:`BslibChargingParameters.minimum_charging_power_in_watt`). So when the bound is not above that minimum,
        which happens just below full, the battery takes nothing and the maximum is 0 W. For example, the same battery
        at 0.9995 and 900 s steps could fill its 5.55 Wh at 22.2 W, but its minimum of 30 W stops it, so the maximum
        is 0 W. Publishing 22.2 W instead would announce a power the battery refuses. An offer at or below the
        minimum is also not taken when the bound is larger.

        Args:
            parameters: The battery's capacity, rated and minimum charging powers and recharge threshold.
            state_of_charge: The state of charge at the step's start, dimensionless between 0 and 1.
            recharging_is_blocked: Whether the recharge hysteresis blocks charging at the step's start.
            seconds_per_timestep: The step length, in s.

        Returns:
            The largest AC power the battery takes in this step, in W; either 0 or above the minimum charging power.

        Raises:
            ValueError: If the step length is not positive.
        """
        if seconds_per_timestep <= 0:
            raise ValueError(f"The step length must be positive, got {seconds_per_timestep} s.")
        charging_limit_state_of_charge = parameters.recharge_threshold_state_of_charge if recharging_is_blocked else 1.0
        if state_of_charge >= charging_limit_state_of_charge:
            return 0.0
        remaining_capacity_in_watt_hour = parameters.capacity_in_watt_hour * (1.0 - state_of_charge)
        filling_power_in_watt = remaining_capacity_in_watt_hour * Battery.SECONDS_PER_HOUR / seconds_per_timestep
        bound_in_watt = min(parameters.rated_charging_power_in_watt, filling_power_in_watt)
        if bound_in_watt <= parameters.minimum_charging_power_in_watt:
            return 0.0
        return bound_in_watt

    @staticmethod
    def largest_discharging_power_in_watt(
        parameters: BslibDischargingParameters, *, state_of_charge: float, seconds_per_timestep: int
    ) -> float:
        """Return the largest AC power a bslib battery can discharge in one step without taking its cells below empty, in W.

        The cells give the DC power, which is the AC power plus the inverter's discharge loss, and lose the square root
        of the cell efficiency on the way. So the DC power may take at most the stored energy times that root over the
        step: ``p + loss(p) <= E * sqrt(eta) * 3600 / dt``, with the loss ``quadratic * p**2 + linear * p + constant``.
        The largest ``p`` is the positive root of that quadratic, less a share of 1e-9 of the content
        (:attr:`DISCHARGE_ROUNDING_MARGIN`) against rounding. For example, SG1 with 10 kWh and 5 kW at a state of
        charge of 0.001 (10 Wh) and 900 s may draw 38.99 W of DC, which gives 9.0 W of AC after the 30 W idle loss;
        bslib refuses a discharge that small (its minimum is the idle loss), so the battery stays as it is. Empty, or
        below, it discharges nothing.

        Args:
            parameters: The battery's capacity, discharge loss and cell efficiency.
            state_of_charge: The state of charge at the step's start, dimensionless between 0 and 1.
            seconds_per_timestep: The step length, in s.

        Returns:
            The largest AC discharge, in W; 0 or positive.

        Raises:
            ValueError: If the step length is not positive.
        """
        if seconds_per_timestep <= 0:
            raise ValueError(f"The step length must be positive, got {seconds_per_timestep} s.")
        largest_dc_power_in_watt = (
            state_of_charge
            * (1.0 - Battery.DISCHARGE_ROUNDING_MARGIN)
            * parameters.capacity_in_watt_hour
            * math.sqrt(parameters.cell_round_trip_efficiency)
            * Battery.SECONDS_PER_HOUR
            / seconds_per_timestep
        )
        surplus_in_watt = largest_dc_power_in_watt - parameters.constant_loss_in_watt
        if surplus_in_watt <= 0.0:
            return 0.0
        slope = 1.0 + parameters.linear_loss_coefficient
        quadratic = parameters.quadratic_loss_coefficient_per_watt
        if quadratic == 0.0:
            return surplus_in_watt / slope
        return (math.sqrt(slope * slope + 4.0 * quadratic * surplus_in_watt) - slope) / (2.0 * quadratic)

    def write_to_report(self) -> List[str]:
        """Write to report."""
        return self.battery_config.get_string_dict()

    @staticmethod
    def get_battery_aging_information(config: BatteryConfig) -> Tuple[float, float]:
        """Calculate battery aging.

        This is used to calculate investment costs for battery per simulated period.
        Battery aging is ROUGHLY approximated by costs for each virtual charging cycle used in simulated period
        (costs_per_cycle = investment / lifetime_in_cycles).
        """
        # Todo: Think about better approximation for costs of battery aging

        virtual_number_of_full_charge_cycles = (
            config.charge_in_kwh / concrete(config.custom_battery_capacity_generic_in_kilowatt_hour)
        )
        # virtual_number_of_full_discharge_cycles = self.battery_config.discharge_in_kwh / self.battery_config.custom_battery_capacity_generic_in_kilowatt_hour

        return virtual_number_of_full_charge_cycles, config.lifetime_in_cycles

    @staticmethod
    def get_cost_capex(
        config: BatteryConfig, simulation_parameters: SimulationParameters
    ) -> CapexCostDataClass:  # pylint: disable=unused-argument
        """Returns investment cost, CO2 emissions and lifetime."""

        # Note for the parity harness: the legacy computation below scales the kWh capacity by
        # 1e-3 (latent unit bug, roadmap/cost_module_issues.md #20a); get_cost_facts() declares the
        # physically correct size, so the parity report shows an explained battery delta.
        component_type = ComponentType.BATTERY
        kpi_tag = KpiTagEnumClass.BATTERY
        unit = Units.KWH
        size_of_energy_system = concrete(config.custom_battery_capacity_generic_in_kilowatt_hour) * 1e-3

        capex_cost_data_class = (
            CapexComputationHelperFunctions.compute_capex_costs_and_emissions(
                simulation_parameters=simulation_parameters,
                component_type=component_type,
                unit=unit,
                size_of_energy_system=size_of_energy_system,
                config=config,
                kpi_tag=kpi_tag
            )
        )

        # Todo: think about livetime in cycles not in years
        (virtual_number_of_full_charge_cycles, lifetime_in_cycles) = Battery.get_battery_aging_information(
            config=config
        )
        if lifetime_in_cycles > 0:
            capex_per_simulated_period = (capex_cost_data_class.capex_investment_cost_in_euro / lifetime_in_cycles) * (virtual_number_of_full_charge_cycles)
            device_co2_footprint_per_simulated_period = (capex_cost_data_class.device_co2_footprint_in_kg / lifetime_in_cycles) * (
                virtual_number_of_full_charge_cycles
            )

        else:
            log.warning("Capex calculation not valid. Check lifetime_in_cycles in Configuration of Battery.")
            return capex_cost_data_class

        # overwrite capex and emission based on battery cycles
        capex_cost_data_class.capex_investment_cost_for_simulated_period_in_euro = capex_per_simulated_period
        capex_cost_data_class.device_co2_footprint_for_simulated_period_in_kg = device_co2_footprint_per_simulated_period

        config = CapexComputationHelperFunctions.overwrite_config_values_with_new_capex_values(config=config, capex_cost_data_class=capex_cost_data_class)
        return capex_cost_data_class

    def get_cost_facts(self) -> ComponentCostFacts:
        """Cost facts for the lifecycle cost engine (roadmap/cost_spec.md §3.3, §9.1).

        Declares the battery as one priced subject: a `BATTERY` entry of the cost database, sized
        by its **capacity in kWh** — the unit batteries are quoted in (EUR/kWh), and the
        unit the database row must therefore declare as its `per_unit`. The config field is
        already in kilowatt-hours, so no conversion happens here; a factor slipped in at this line
        would silently move the whole battery investment by three orders of magnitude.

        Everything monetary comes from the database unless the config carries an explicit figure
        (from the building sizer or a RenoVisor request), in which case it is passed through as a
        per-field override together with the `override_source` the provenance ledger requires.
        The legacy `get_cost_capex` above is deliberately left as it is; the parity report
        compares the two.

        Returns:
            The facts for this battery; never None, since the class declares `PRICED`.
        """
        config = self.battery_config
        return ComponentCostFacts(
            asset_class=ComponentType.BATTERY,
            size=concrete(config.custom_battery_capacity_generic_in_kilowatt_hour),
            size_unit=Units.KWH,
            kpi_tag=KpiTagEnumClass.BATTERY,
            investment_cost_override_in_euro=(
                UncertainValue.exact(config.investment_costs_in_euro)
                if config.investment_costs_in_euro is not None
                else None
            ),
            lifetime_override_in_years=config.lifetime_in_years,
            embodied_co2_override_in_kg=config.device_co2_footprint_in_kg,
            # See generic_pv_system: any of the three overrides needs the provenance, not just
            # the investment.
            override_source=(
                "component config (e.g. building_sizer / RenoVisor request)"
                if (
                    config.investment_costs_in_euro is not None
                    or config.lifetime_in_years is not None
                    or config.device_co2_footprint_in_kg is not None
                )
                else None
            ),
        )

    def get_cost_opex(self, all_outputs: List, postprocessing_results: pd.DataFrame,) -> OpexCostDataClass:
        """Calculate the OPEX: the maintenance, and the electricity the battery lost, priced and with its CO2.

        The lost electricity is what was charged minus what was discharged minus the increase of the stored energy over
        the run (:meth:`KpiHelperClass.compute_storage_losses_in_kilowatt_hour`), so energy the battery still holds at
        the end, or held already at the start, is not booked as a loss. The three energies enter unrounded, the same
        sums the KPI "Battery losses" uses, and only the loss is rounded, to 0.01 kWh, the resolution of the OPEX
        table. Rounding each term first could put the loss up to 0.15 kWh off the KPI, and below zero for a battery
        that barely cycles. The charged energy here includes the standby draw (:attr:`Battery.AcBatteryPowerUsed`), so the
        lost electricity includes it as well: the battery uses it up as surely as its conversion losses. The KPI
        "Battery losses" leaves the standby out, so the OPEX exceeds it by the KPI "Battery standby energy".

        The charged energy without standby and the discharged energy are also stored on the config, rounded to 0.1 kWh,
        as ``charge_in_kwh`` and ``discharge_in_kwh``; :meth:`get_battery_aging_information` counts the charge cycles
        from them so idle standby does not inflate cell cycling.

        Raises:
            ValueError: If ``all_outputs`` holds no stored-energy output of this battery, which would book the energy
                it holds at the end as lost.
        """
        stored_energy_increase_in_kwh: Optional[float] = None
        charged_energy_in_kwh = 0.0
        discharged_energy_in_kwh = 0.0
        standby_energy_in_kwh = 0.0
        for index, output in enumerate(all_outputs):
            if output.postprocessing_flag is not None and output.component_name == self.component_name:
                if InandOutputType.STORED_ENERGY_INCREASE in output.postprocessing_flag:
                    stored_energy_increase_in_kwh = float(postprocessing_results.iloc[:, index].sum()) / 1e3
                if InandOutputType.STANDBY_CONSUMPTION in output.postprocessing_flag:
                    standby_energy_in_kwh += float(
                        postprocessing_results.iloc[:, index].clip(lower=0).sum()
                        * self.my_simulation_parameters.seconds_per_timestep
                        / 3.6e6
                    )
                if InandOutputType.CHARGE_DISCHARGE in output.postprocessing_flag:
                    charged_energy_in_kwh = float(
                        postprocessing_results.iloc[:, index].clip(lower=0).sum()
                        * self.my_simulation_parameters.seconds_per_timestep
                        / 3.6e6
                    )
                    discharged_energy_in_kwh = float(
                        postprocessing_results.iloc[:, index].clip(upper=0).sum()
                        * self.my_simulation_parameters.seconds_per_timestep
                        / 3.6e6
                    ) * (-1)
        self.battery_config.charge_in_kwh = round(max(charged_energy_in_kwh - standby_energy_in_kwh, 0.0), 1)
        self.battery_config.discharge_in_kwh = round(discharged_energy_in_kwh, 1)
        if stored_energy_increase_in_kwh is None:
            raise ValueError(
                f"The outputs passed to the OPEX of battery {self.component_name} hold no output flagged "
                f"{InandOutputType.STORED_ENERGY_INCREASE.name}, so its losses cannot subtract the change of its "
                "stored energy."
            )
        battery_losses_in_kwh = round(
            KpiHelperClass.compute_storage_losses_in_kilowatt_hour(
                charged_energy_in_kilowatt_hour=charged_energy_in_kwh,
                discharged_energy_in_kilowatt_hour=discharged_energy_in_kwh,
                stored_energy_increase_in_kilowatt_hour=stored_energy_increase_in_kwh,
            ),
            2,
        )

        emissions_and_cost_factors = EmissionFactorsAndCostsForFuelsConfig.get_values_for_year(
            self.my_simulation_parameters.year, self.my_simulation_parameters.country
        )
        co2_per_unit = emissions_and_cost_factors.electricity_footprint_in_kg_per_kwh
        euro_per_unit = emissions_and_cost_factors.electricity_costs_in_euro_per_kwh
        co2_per_simulated_period_in_kg = battery_losses_in_kwh * co2_per_unit
        opex_energy_cost_per_simulated_period_in_euro = battery_losses_in_kwh * euro_per_unit

        opex_cost_data_class = OpexCostDataClass(
            opex_energy_cost_in_euro=opex_energy_cost_per_simulated_period_in_euro,
            opex_maintenance_cost_in_euro=self.calc_maintenance_cost(),
            co2_footprint_in_kg=co2_per_simulated_period_in_kg,
            total_consumption_in_kwh=battery_losses_in_kwh,
            loadtype=LoadTypes.ELECTRICITY,
            kpi_tag=KpiTagEnumClass.BATTERY,
        )

        return opex_cost_data_class

    def get_component_kpi_entries(self, all_outputs: List, postprocessing_results: pd.DataFrame,) -> List[KpiEntry]:
        """Return the energy the battery drew for standby over the run, in kWh, as its one KPI entry.

        The building's battery KPIs ("Battery charging energy", "Battery losses") leave the standby draw out, so that
        their discharged over charged energy is the round trip without standby, which HTW Berlin keeps apart from the
        standby losses; the draw counts with the house's consumption instead. This entry reports it. For example, a
        battery that idles 3,000 h at 16 W reports 48.0 kWh.

        Args:
            all_outputs: Every output of the run, in column order.
            postprocessing_results: The per-step values of every output of the run, each in its declared unit.

        Returns:
            The standby energy entry, rounded to 0.1 kWh.

        Raises:
            ValueError: If ``all_outputs`` holds no ``StandbyPowerInWatt`` output in W for this battery.
        """
        standby_indices = [
            index
            for index, output in enumerate(all_outputs)
            if output.component_name == self.component_name
            and output.field_name == self.StandbyPowerInWatt
            and output.unit == Units.WATT
        ]
        if not standby_indices:
            raise ValueError(
                f"The outputs passed to get_component_kpi_entries of battery {self.component_name} hold no "
                f"{self.StandbyPowerInWatt} output in {Units.WATT.value}."
            )
        standby_energy_in_kwh = sum(
            KpiHelperClass.compute_total_energy_from_power_timeseries(
                power_timeseries_in_watt=postprocessing_results.iloc[:, index],
                time_resolution_in_seconds=self.my_simulation_parameters.seconds_per_timestep,
            )
            for index in standby_indices
        )
        return [
            KpiEntry(
                name=self.STANDBY_ENERGY_KPI,
                unit="kWh",
                value=round(standby_energy_in_kwh, 1),
                tag=KpiTagEnumClass.BATTERY,
                description=self.component_name,
            )
        ]


@dataclass(frozen=True)
class BatteryState:
    """The battery's state from one step to the next: its state of charge and its recharge hysteresis.

    ``i_simulate`` starts from the saved state and writes the state the step ends with; ``i_save_state`` makes the
    converged pass's state the next step's start.
    """

    #: State of charge of the battery, dimensionless between 0 and 1. No default: the battery states its start value
    #: once, as :attr:`Battery.INITIAL_STATE_OF_CHARGE`.
    state_of_charge: float
    #: Whether bslib's recharge hysteresis blocks charging: set only when a step ended above a state of charge of 1,
    #: cleared below the threshold (see :meth:`BslibChargingParameters.recharging_is_blocked`).
    recharging_is_blocked: bool = False

    def clone(self) -> "BatteryState":
        """Return a copy of the battery state."""
        return BatteryState(
            state_of_charge=self.state_of_charge,
            recharging_is_blocked=self.recharging_is_blocked,
        )
