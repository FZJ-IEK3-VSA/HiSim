"""Adapter classes wrapping bslib's ``ACBatMod`` parameters and measured idle losses."""

import dataclasses
import math
from dataclasses import dataclass
from typing import ClassVar, Tuple

from bslib import bslib as bsl


class BslibMeasuredIdleLosses:
    """Adapter that builds bslib's AC battery model and, for its generic system, sets the idle loss and standby draw.

    Terms: the **idle loss** is the part of the inverter's loss that does not depend on the power passing through
    (control electronics, communication, switching); bslib models the inverter loss as ``a·u² + b·u + c`` in W, with
    ``u`` the AC power as a share of the rating, and ``c`` is the idle loss. The **minimum power** is the smallest AC
    power bslib charges or discharges with; bslib sets it equal to the idle loss. The **standby draw** is the AC power
    the system takes while it neither charges nor discharges.

    bslib's generic system ``SG1`` multiplies every coefficient by the rating in kW, so its idle loss grows with the
    inverter: 18.23 W per kW charging and 19.31 W per kW discharging, 203 W and 215 W at the former 11.1 kW of the
    sizer twins, and it has no standby draw. Measured inverters lose 16 to 52 W at idle whatever their rating. So this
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
    either of the first two takes a few watts more or less than ``Battery.maximum_charging_power_in_watt`` says.
    """

    #: The usable capacity, in Wh.
    capacity_in_watt_hour: float
    #: The rated AC charging power of the converter, in W.
    rated_charging_power_in_watt: float
    #: The smallest AC power the converter charges with, in W; bslib charges nothing at or below it.
    minimum_charging_power_in_watt: float
    #: The state of charge, dimensionless between 0 and 1, the battery must fall below before it charges again once
    #: bslib's recharge hysteresis (``_threshold``) has been set. bslib sets ``_threshold`` only when a step ends with
    #: a state of charge strictly above 1, which none of bslib 0.7's AC systems (``SG1``, ``S2``) ever reach; only a
    #: system with a positive stationary charging deviation (``_P_AC2BAT_DEV > 0``) could trigger it (see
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
        """Return whether a bslib battery's internal recharge-hysteresis flag is set after its last simulated step.

        bslib stores the flag as ``ACBatMod._threshold``, sets it only when a step ends with ``soc > 1``, and clears
        it once ``soc <= _SOC_THRESHOLD``; while it is set, charging is blocked at ``soc >= _SOC_THRESHOLD``. None of
        bslib 0.7's AC systems (``SG1`` with ``_P_AC2BAT_DEV = 0 W``, ``S2`` with ``-1.5 W``) can pass ``soc = 1``
        from a valid state because ``avoid_overcharging`` caps AC power at the remaining capacity, non-positive
        charging deviation never raises it, and inverter and cell losses keep the end-of-step state of charge below 1
        (so ``_threshold`` stays ``False`` throughout). Only a future system with a positive charging deviation
        (``_P_AC2BAT_DEV > 0``) could push a step past 1 and set the flag; pairing this reader with
        :meth:`set_recharging_is_blocked` keeps ``_threshold`` inside ``BatteryState`` across save/restore.

        Args:
            battery: The bslib battery model, after a call of its ``simulate``.

        Returns:
            Whether the recharge hysteresis blocks charging at ``soc >= _SOC_THRESHOLD``.
        """
        return bool(battery._threshold)  # pylint: disable=protected-access  # bslib has no accessor

    @staticmethod
    def set_recharging_is_blocked(battery: bsl.ACBatMod, blocked: bool) -> None:
        """Write the saved recharge-hysteresis flag back into bslib's ``ACBatMod._threshold``.

        ``ACBatMod._threshold`` lives on the bslib instance and is mutated by ``simulate``. Writing the saved flag
        from ``BatteryState`` back on restore and before each ``simulate`` call prevents a system that sets
        ``_threshold`` mid-step (for example one with a positive stationary charging deviation) from leaking that flag
        across convergence passes of the same time step.

        Args:
            battery: The bslib battery model whose internal flag is synchronized.
            blocked: Whether recharge hysteresis blocks charging at the start of the step.
        """
        battery._threshold = bool(blocked)  # pylint: disable=protected-access  # bslib has no accessor


@dataclass(frozen=True)
class BslibDischargingParameters:
    """The parameters of a bslib battery that bound how much it can discharge in one step without going below empty.

    bslib caps a discharge at 90 % of the stored energy on the AC side only; its inverter loss then takes the cells
    below 0 when little is left (SG1 with 10 kWh at 900 s reached a state of charge of -0.00225). Below 0, bslib
    turns a deficit into a small charge from the grid. The battery therefore caps the DC withdrawal itself
    (``Battery.largest_discharging_power_in_watt``), from these parameters, which :meth:`of_battery` reads from the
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
