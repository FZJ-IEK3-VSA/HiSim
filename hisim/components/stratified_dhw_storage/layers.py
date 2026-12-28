"""Pure sub-stepped N-layer solver for a stratified water tank: the hot-water cylinder and the space-heating buffer.

The solver integrates ``N >= 2`` equal-volume horizontal water layers (layer 1 at the bottom, layer ``N`` at the top)
over one simulation step of length ``dt_s`` by running ``n`` explicit upwind sub-steps of length ``dt_s / n`` with
buoyancy inversion merging after each sub-step (``roadmap/stratified_water_storage_spec.md`` §4.2–§4.4, §4.7–§4.8).

Within one simulation step the pass's inputs (coil supply temperatures and flows, tap demand and ambient temperature)
are held constant across all ``n`` sub-steps. The sub-step count ``n`` follows the combined rule (D1, §4.4):

* ``n = 1`` in a flow-free pass (every coil flow and the tap demand are zero);
* otherwise ``n = max(ceil(dt_s / 60 s), ceil(max_k Co_k), n_max)``, where ``Co_k`` is layer ``k``'s worst-case
  Courant number over the full step and ``n_max`` is the largest ``n`` used by an earlier pass of the same step.

This module is pure arithmetic on the standard library and :mod:`hisim.hydronics`; it holds no component class and no
mutable state. The solver is a :class:`~hisim.subcomponents.base.Subcomponent`: the tank's component builds one from its
configuration and calls :meth:`StratifiedLayers.step` in every pass.
"""

from __future__ import annotations

import math
import operator
from dataclasses import dataclass
from typing import ClassVar, List, NamedTuple, Sequence, Tuple

from hisim import hydronics
from hisim.subcomponents.base import Subcomponent


class StratifiedTankConfigError(hydronics.HydronicsError):
    """A configuration error of a stratified water tank refused when the tank is built."""


class InvalidNumberOfLayersError(StratifiedTankConfigError):
    """The number of layers is not an integer, or is below the smallest one allowed: 2 for a tank."""


class PortHeightOutOfRangeError(StratifiedTankConfigError):
    """A coil port or sensor pocket height lies outside ``[0, 1]`` (or a layer index outside ``1..N``)."""


class InvertedCoilPortsError(StratifiedTankConfigError):
    """A charging coil's outlet lies above its inlet."""


class InvertedSensorPocketsError(StratifiedTankConfigError):
    """A tank's sensor pockets are not in the order of their names from top to bottom, or the backup's lies below its coil's outlet."""


class ConductionStabilityError(StratifiedTankConfigError):
    """Explicit inter-layer conduction violates ``2 UA_cond dt / C_k <= 1`` at the full step length."""


#: How much each layer counts at one height or over one interval of heights: ``((layer, weight), ...)`` with layers from 1 at
#: the bottom, each at most once, and positive weights that add up to 1. :meth:`StratifiedLayers.height_weights` and
#: :meth:`StratifiedLayers.interval_weights` give such weights; :class:`CoilPorts` refuses others.
LayerWeights = Tuple[Tuple[int, float], ...]


@dataclass(frozen=True)
class CoilPorts:
    """How the inlet and the outlet of one circuit divide its water among the layers.

    For example, in ten layers an inlet at 0.7 of the height lies midway between the centres of the layers 7 and 8, so
    each of them takes half of the water: ``((7, 0.5), (8, 0.5))``.
    """

    #: Largest error of a sum of weights. It leaves room for rounding only: water that enters by one sum and leaves by
    #: another is heat the balance cannot explain, at 1 kg/s and 60 K in one hour 2.5e-10 Wh for an error of 1e-15.
    WEIGHT_SUM_TOLERANCE: ClassVar[float] = 1e-15

    #: The layers the supply enters and their shares of the flow.
    inlet_weights: LayerWeights
    #: The layers the return leaves from and their shares of the flow. They lie at or below the inlet's, except in a tank
    #: that allows upward circuits (:attr:`StratifiedLayers.allow_upward_circuits`).
    outlet_weights: LayerWeights

    def __post_init__(self) -> None:
        """Refuse an inlet or an outlet that does not divide the whole flow among layers (:meth:`refuse_invalid_weights`)."""
        self.refuse_invalid_weights(self.inlet_weights, "inlet_weights")
        self.refuse_invalid_weights(self.outlet_weights, "outlet_weights")

    @classmethod
    def refuse_invalid_weights(cls, weights: LayerWeights, label: str) -> None:
        """Refuse weights that are not positive shares of 1 in different layers.

        For example, ``((5, 0.5), (6, 0.5))`` passes, ``((5, 0.5), (6, 0.4))`` would lose a tenth of the water. Whether the
        tank has that many layers is known only to :class:`StratifiedLayers`.

        Args:
            weights: The weights of one port.
            label: The name of the port in the message.

        Raises:
            StratifiedTankConfigError: If there is no weight, a layer comes twice, or the weights do not add up to 1.
            PortHeightOutOfRangeError: If a layer is not an integer of at least 1, or a weight is not in ``(0, 1]``.
        """
        if not weights:
            raise StratifiedTankConfigError(f"{label} must contain at least one (layer, weight) pair.")
        for layer, weight in weights:
            if not (_is_plain_int(layer) and layer >= 1):
                raise PortHeightOutOfRangeError(f"{label}: a layer must be an integer >= 1, got {layer!r}.")
            if not 0.0 < weight <= 1.0:
                raise PortHeightOutOfRangeError(f"{label}: a weight must be > 0 and <= 1, got {weight!r}.")
        if len({layer for layer, _ in weights}) != len(weights):
            raise StratifiedTankConfigError(f"{label} must name every layer once, got {weights!r}.")
        weight_sum = math.fsum(weight for _, weight in weights)
        if abs(weight_sum - 1.0) > cls.WEIGHT_SUM_TOLERANCE:
            raise StratifiedTankConfigError(f"{label} must add up to 1, got {weight_sum!r}.")


class LayerStep(NamedTuple):
    """The result of one simulation step of :class:`StratifiedLayers`.

    A named tuple, since the tank builds one in every pass of every step.

    Every energy term comes from the same ``n`` sub-steps, so
    ``sum(coil_heat_j_per_coil) - tap_heat_j - loss_j == stored_energy_change_j`` holds to float precision, and
    ``coil_heat_j_per_coil[c] == circuit_power_w(m_c, T_sup,c, coil_return_c_per_coil[c]) * dt_s``.
    """

    #: Layer temperatures at the end of the step, after the last sub-step's buoyancy merge, bottom to top, in °C.
    t_end_c_per_layer: Tuple[float, ...]
    #: Per-coil return temperature, in °C: the start-of-sub-step temperature at the coil's outlet, which is the mean of the
    #: outlet's layers by their weights, averaged over the sub-steps.
    coil_return_c_per_coil: Tuple[float, ...]
    #: Per-coil heat transferred into the tank over the step, in J.
    coil_heat_j_per_coil: Tuple[float, ...]
    #: Mean hot-water mass flow drawn from the top layer by the tap mixing valve over the step, in kg/s.
    tap_hot_water_kg_per_s: float
    #: Total thermal energy drawn at the tap over the step, positive, in J.
    tap_heat_j: float
    #: Mean unmet share of the tap demand across the sub-steps, dimensionless, in [0, 1] (0 when demand is 0).
    tap_unmet_fraction: float
    #: Total unmet hot-water heat demand over the step, in J.
    tap_unmet_heat_j: float
    #: Total standby heat lost to the surroundings over the step, in J.
    loss_j: float
    #: Change in stored internal energy over the step, ``C_k * sum(T_end,k - T0_k)``, in J.
    stored_energy_change_j: float
    #: Number of sub-steps ``n`` executed for this pass.
    number_of_substeps: int
    #: Worst-case layer Courant number ``max_k Co_k`` of this pass over the full step (0 when flow-free).
    max_courant_number: float


def _is_plain_int(value: object) -> bool:
    """Return True if ``value`` is an ``int`` and not a ``bool``."""
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class StratifiedLayers(Subcomponent):
    """Immutable geometry, thermal properties and pure sub-stepped solver for an N-layer stratified cylinder.

    Built once from the tank's configuration (validated in ``__post_init__``); :meth:`step` is stateless and takes
    the step's running maximum sub-step count ``largest_earlier_number_of_substeps`` as an input argument.
    """

    #: Longest sub-step permitted by the combined rule when water flows, in s (§4.4).
    LONGEST_SUBSTEP_IN_SECONDS: ClassVar[float] = 60.0

    #: How near a height has to be to the centre of a layer to read that layer alone, in layer heights (``h * N``); also the
    #: height difference up to which an interval is one height. It absorbs rounding: 0.14 in 25 layers is a centre, but
    #: ``0.14 * 25`` is a little more than 3.5.
    BOUNDARY_TOLERANCE: ClassVar[float] = 1e-9

    #: Number of equal-volume layers ``N >= 2`` (layer 1 bottom, layer N top).
    number_of_layers: int
    #: Water mass of each layer ``M_k = M / N``, in kg.
    layer_mass_kg: float
    #: Heat capacity of each layer ``C_k = M_k c``, in J/K.
    layer_heat_capacity_j_per_k: float
    #: Standby loss coefficient ``UA_k`` of each layer (bottom to top), in W/K.
    layer_loss_coefficients_w_per_k: Tuple[float, ...]
    #: Vertical thermal conductance between neighbouring layers ``UA_cond = lambda_eff * A / (H / N)``, in W/K.
    interlayer_conductance_w_per_k: float
    #: The inlet and the outlet of each charging coil.
    coil_ports: Tuple[CoilPorts, ...]
    #: Warm water temperature delivered at the tap, in °C.
    tap_temperature_c: float
    #: Cold mains water temperature entering the bottom layer on a tap draw, in °C.
    mains_water_temperature_c: float
    #: Full simulation step duration ``dt``, in s.
    dt_s: float
    #: Whether circuits whose outlet lies above their inlet (upward through-flow, e.g. a space-heating distribution
    #: draw returning at the bottom and drawing from the top) are allowed; False by default for downward DHW coils.
    #: It holds for every circuit of the tank, so the component that sets it checks the direction of each circuit itself.
    allow_upward_circuits: bool = False

    @staticmethod
    def refuse_invalid_number_of_layers(number_of_layers: int) -> None:
        """Refuse a tank of fewer than two layers, or of a part of a layer.

        Args:
            number_of_layers: Number of layers ``N``.

        Raises:
            InvalidNumberOfLayersError: If it is not an integer >= 2.
        """
        if not _is_plain_int(number_of_layers) or number_of_layers < 2:
            raise InvalidNumberOfLayersError(f"number_of_layers must be an integer >= 2, got {number_of_layers!r}.")

    def __post_init__(self) -> None:
        """Validate all build-time invariants (§4.7, D6)."""
        self.refuse_invalid_number_of_layers(self.number_of_layers)
        if not (math.isfinite(self.layer_mass_kg) and self.layer_mass_kg > 0.0):
            raise hydronics.NonPositiveHeatCapacityError(
                f"layer_mass_kg must be finite and > 0 kg, got {self.layer_mass_kg!r}."
            )
        if not (math.isfinite(self.layer_heat_capacity_j_per_k) and self.layer_heat_capacity_j_per_k > 0.0):
            raise hydronics.NonPositiveHeatCapacityError(
                f"layer_heat_capacity_j_per_k must be finite and > 0 J/K, got {self.layer_heat_capacity_j_per_k!r}."
            )
        if not (math.isfinite(self.dt_s) and self.dt_s > 0.0):
            raise hydronics.NonPositiveTimestepError(f"dt_s must be finite and > 0 s, got {self.dt_s!r}.")
        if len(self.layer_loss_coefficients_w_per_k) != self.number_of_layers:
            raise StratifiedTankConfigError(
                f"Expected {self.number_of_layers} layer loss coefficients, got "
                f"{len(self.layer_loss_coefficients_w_per_k)}."
            )
        for ua_k in self.layer_loss_coefficients_w_per_k:
            if not (math.isfinite(ua_k) and ua_k >= 0.0):
                raise hydronics.NegativeHeatLossCoefficientError(
                    f"Every layer loss coefficient UA_k must be finite and >= 0 W/K, got {ua_k!r}."
                )
        if not (math.isfinite(self.interlayer_conductance_w_per_k) and self.interlayer_conductance_w_per_k >= 0.0):
            raise hydronics.NegativeHeatLossCoefficientError(
                f"interlayer_conductance_w_per_k must be finite and >= 0 W/K, "
                f"got {self.interlayer_conductance_w_per_k!r}."
            )
        if not (
            math.isfinite(self.tap_temperature_c)
            and math.isfinite(self.mains_water_temperature_c)
            and self.tap_temperature_c > self.mains_water_temperature_c
        ):
            raise hydronics.ValveTemperatureOrderError(
                f"tap_temperature_c must be above mains_water_temperature_c, got "
                f"tap_temperature_c={self.tap_temperature_c!r}, "
                f"mains_water_temperature_c={self.mains_water_temperature_c!r}."
            )
        for index, ports in enumerate(self.coil_ports):
            highest_layer = max(layer for layer, _ in (*ports.inlet_weights, *ports.outlet_weights))
            if highest_layer > self.number_of_layers:
                raise PortHeightOutOfRangeError(
                    f"Coil {index} has a port in layer {highest_layer} of a tank of {self.number_of_layers} layers."
                )
            flows_of_one_kg_per_s = self.through_flows(
                number_of_layers=self.number_of_layers,
                coil_ports=(ports,),
                coil_flows_kg_per_s=(1.0,),
                tap_draw_kg_per_s=0.0,
            )
            if not self.allow_upward_circuits and max(flows_of_one_kg_per_s) > self.BOUNDARY_TOLERANCE:
                raise InvertedCoilPortsError(
                    f"Coil {index} moves water upward: its outlet ({ports.outlet_weights!r}) lies above its inlet "
                    f"({ports.inlet_weights!r})."
                )
        conduction_number = 2.0 * self.interlayer_conductance_w_per_k * self.dt_s / self.layer_heat_capacity_j_per_k
        if conduction_number > 1.0:
            raise ConductionStabilityError(
                f"Explicit inter-layer conduction is unstable at the full step length dt_s={self.dt_s:g} s: "
                f"2 * UA_cond * dt / C_k = {conduction_number:.4g} > 1.0 "
                f"(N={self.number_of_layers}, UA_cond={self.interlayer_conductance_w_per_k:.4g} W/K, "
                f"C_k={self.layer_heat_capacity_j_per_k:.4g} J/K)."
            )

    @classmethod
    def from_tank_geometry(
        cls,
        *,
        volume_in_liter: float,
        number_of_layers: int,
        heat_transfer_coefficient_w_per_m2_k: float,
        effective_vertical_conductivity_w_per_m_k: float,
        coil_height_fractions: Sequence[Tuple[float, float]],
        tap_temperature_c: float,
        mains_water_temperature_c: float,
        dt_s: float,
        allow_upward_circuits: bool = False,
    ) -> "StratifiedLayers":
        """Build :class:`StratifiedLayers` from cylindrical tank geometry (``H = 4 R``) and fractional port heights.

        Uses the cylinder geometry of ``SimpleWaterStorage.calculate_surface_area_of_storage`` (§4.2):
        ``R = (V / (4 pi))^(1/3)``, ``H = 4 R``, cross-section ``A = pi R^2``, side area ``2 pi R H`` split equally
        across all ``N`` layers, with one end cap ``A`` added to the bottom layer (layer 1) and one to the top layer
        (layer ``N``).

        Args:
            volume_in_liter: Tank water volume, in l, > 0.
            number_of_layers: Number of layers ``N``, integer >= 2.
            heat_transfer_coefficient_w_per_m2_k: Wall U-value ``U``, in W/(m² K), >= 0.
            effective_vertical_conductivity_w_per_m_k: Effective vertical conductivity ``lambda_eff``, in W/(m K), >= 0.
            coil_height_fractions: Sequence of ``(inlet_height_fraction, outlet_height_fraction)`` pairs in ``[0, 1]``
                with ``outlet_height_fraction <= inlet_height_fraction`` unless ``allow_upward_circuits``.
            tap_temperature_c: Warm tap temperature ``T_warm``, in °C, above ``mains_water_temperature_c``.
            mains_water_temperature_c: Cold mains water temperature ``T_cold``, in °C.
            dt_s: Simulation step duration ``dt``, in s, > 0.
            allow_upward_circuits: Whether a circuit may leave the tank above the height it enters, as one that draws heat does.

        Returns:
            A validated :class:`StratifiedLayers` instance.

        Raises:
            InvalidNumberOfLayersError: If ``number_of_layers`` is not an integer >= 2.
            NonPositiveHeatCapacityError: If ``volume_in_liter`` is zero, negative, infinite or NaN.
            NonPositiveTimestepError: If ``dt_s`` is zero, negative, infinite or NaN.
            NegativeHeatLossCoefficientError: If U-value or conductivity is negative or non-finite.
            ValveTemperatureOrderError: If ``tap_temperature_c`` is not above ``mains_water_temperature_c``.
            PortHeightOutOfRangeError: If any coil height lies outside ``[0, 1]``.
            InvertedCoilPortsError: If any coil's outlet height exceeds its inlet height without ``allow_upward_circuits``.
            ConductionStabilityError: If ``2 UA_cond dt / C_k > 1`` at the full step length.
        """
        cls.refuse_invalid_number_of_layers(number_of_layers)
        if not (math.isfinite(volume_in_liter) and volume_in_liter > 0.0):
            raise hydronics.NonPositiveHeatCapacityError(
                f"volume_in_liter must be finite and > 0 l, got {volume_in_liter!r}."
            )
        if not (math.isfinite(heat_transfer_coefficient_w_per_m2_k) and heat_transfer_coefficient_w_per_m2_k >= 0.0):
            raise hydronics.NegativeHeatLossCoefficientError(
                f"heat_transfer_coefficient_w_per_m2_k must be finite and >= 0, "
                f"got {heat_transfer_coefficient_w_per_m2_k!r}."
            )
        if not (
            math.isfinite(effective_vertical_conductivity_w_per_m_k)
            and effective_vertical_conductivity_w_per_m_k >= 0.0
        ):
            raise hydronics.NegativeHeatLossCoefficientError(
                f"effective_vertical_conductivity_w_per_m_k must be finite and >= 0, "
                f"got {effective_vertical_conductivity_w_per_m_k!r}."
            )

        coil_ports: List[CoilPorts] = []
        for index, (inlet_height, outlet_height) in enumerate(coil_height_fractions):
            inlet_weights = cls.height_weights(inlet_height, number_of_layers)
            outlet_weights = cls.height_weights(outlet_height, number_of_layers)
            if not allow_upward_circuits and outlet_height > inlet_height:
                raise InvertedCoilPortsError(
                    f"Coil {index} outlet height ({outlet_height!r}) lies above inlet height ({inlet_height!r})."
                )
            coil_ports.append(CoilPorts(inlet_weights=inlet_weights, outlet_weights=outlet_weights))

        volume_m3 = volume_in_liter / hydronics.UnitConversion.LITERS_PER_CUBIC_METER
        radius_m = (volume_m3 / (4.0 * math.pi)) ** (1.0 / 3.0)
        height_m = 4.0 * radius_m
        cross_section_m2 = math.pi * radius_m * radius_m
        side_area_per_layer_m2 = (2.0 * math.pi * radius_m * height_m) / number_of_layers
        layer_areas_m2 = tuple(
            side_area_per_layer_m2 + (cross_section_m2 if idx in (0, number_of_layers - 1) else 0.0)
            for idx in range(number_of_layers)
        )
        layer_loss_coefficients_w_per_k = tuple(heat_transfer_coefficient_w_per_m2_k * area for area in layer_areas_m2)
        interlayer_conductance_w_per_k = (
            effective_vertical_conductivity_w_per_m_k * cross_section_m2 / (height_m / number_of_layers)
        )
        total_mass_kg = hydronics.Water.DENSITY_KG_PER_LITER * volume_in_liter
        layer_mass_kg = total_mass_kg / number_of_layers
        layer_heat_capacity_j_per_k = layer_mass_kg * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K

        return cls(
            number_of_layers=number_of_layers,
            layer_mass_kg=layer_mass_kg,
            layer_heat_capacity_j_per_k=layer_heat_capacity_j_per_k,
            layer_loss_coefficients_w_per_k=layer_loss_coefficients_w_per_k,
            interlayer_conductance_w_per_k=interlayer_conductance_w_per_k,
            coil_ports=tuple(coil_ports),
            tap_temperature_c=tap_temperature_c,
            mains_water_temperature_c=mains_water_temperature_c,
            dt_s=dt_s,
            allow_upward_circuits=allow_upward_circuits,
        )

    @classmethod
    def height_weights(cls, height_fraction: float, number_of_layers: int) -> LayerWeights:
        """Return how much each layer counts at one height of the tank, by linear interpolation between the layers' centres.

        Layer ``k`` has its centre at ``(k - 0.5) / N`` of the height. A height between two centres counts the nearer layer
        more: in ten layers 0.7 gives ``((7, 0.5), (8, 0.5))`` and 0.68 gives layer 7 a weight of 0.7. At a centre
        (:attr:`BOUNDARY_TOLERANCE`) only its layer counts, below the first and above the last centre only the bottom or
        the top one. So a port that moves a little changes the result a little, whatever the number of layers.

        Args:
            height_fraction: Height as a fraction of the tank's height from the bottom, in ``[0, 1]``.
            number_of_layers: Number of layers ``N``, integer >= 2.

        Returns:
            One or two layers and their weights, which add up to 1.

        Raises:
            InvalidNumberOfLayersError: If ``number_of_layers`` is not an integer >= 2.
            PortHeightOutOfRangeError: If ``height_fraction`` is outside ``[0, 1]`` or NaN.
        """
        cls.refuse_invalid_number_of_layers(number_of_layers)
        if not 0.0 <= height_fraction <= 1.0:
            raise PortHeightOutOfRangeError(f"Port height fraction must be in [0, 1], got {height_fraction!r}.")
        scaled = height_fraction * number_of_layers - 0.5
        if scaled <= cls.BOUNDARY_TOLERANCE:
            return ((1, 1.0),)
        if scaled >= (number_of_layers - 1) - cls.BOUNDARY_TOLERANCE:
            return ((number_of_layers, 1.0),)
        nearest = round(scaled)
        if abs(scaled - nearest) <= cls.BOUNDARY_TOLERANCE:
            return ((nearest + 1, 1.0),)
        low_idx = math.floor(scaled)
        high_weight = scaled - low_idx
        low_weight = 1.0 - high_weight
        return ((low_idx + 1, low_weight), (low_idx + 2, high_weight))

    @staticmethod
    def weighted_temperature(temperatures_c: Sequence[float], weights: LayerWeights) -> float:
        """Return the mean of the layer temperatures by ``weights``, in °C.

        For example, layers of 20, 30 and 50 °C with ``((2, 0.5), (3, 0.5))`` give 40 °C. It runs several times in every
        pass and so checks nothing: the weights are those of :meth:`height_weights`, :meth:`interval_weights` or a
        :class:`CoilPorts` for a tank of as many layers. One and two layers, the usual cases, are added directly, which
        gives the same number as ``fsum``.

        Args:
            temperatures_c: Temperature of every layer, bottom to top, in °C.
            weights: The layers that count and their weights.

        Returns:
            The weighted mean, in °C.
        """
        if len(weights) == 1:
            ((layer, weight),) = weights
            return weight * temperatures_c[layer - 1]
        if len(weights) == 2:
            (low_layer, low_weight), (high_layer, high_weight) = weights
            return low_weight * temperatures_c[low_layer - 1] + high_weight * temperatures_c[high_layer - 1]
        return math.fsum(weight * temperatures_c[layer - 1] for layer, weight in weights)

    @classmethod
    def interval_weights(
        cls, low_height_fraction: float, high_height_fraction: float, number_of_layers: int
    ) -> LayerWeights:
        """Return how much each layer counts in the mean temperature between two heights of the tank.

        It is the exact mean of the temperatures :meth:`height_weights` gives at every height of the interval. Between two
        layer centres the temperature is a straight line, whose mean is its value in the middle, so each such piece counts
        by its length. For example, in ten layers the interval from 0.5 to 0.7 gives the layers 5 to 8 the weights 1/16,
        7/16, 7/16 and 1/16.

        Args:
            low_height_fraction: Lower end, as a fraction of the tank's height from the bottom.
            high_height_fraction: Upper end, at or above the lower one. Two equal ends give the weights of that height.
            number_of_layers: Number of layers ``N``, integer >= 2.

        Returns:
            The layers that count and their weights, which add up to 1 but for rounding.

        Raises:
            InvalidNumberOfLayersError: If ``number_of_layers`` is not an integer >= 2.
            PortHeightOutOfRangeError: If an end is outside ``[0, 1]`` or NaN, or the lower end lies above the upper one.
        """
        cls.refuse_invalid_number_of_layers(number_of_layers)
        if not 0.0 <= low_height_fraction <= high_height_fraction <= 1.0:
            raise PortHeightOutOfRangeError(
                f"An interval of heights must lie in [0, 1] and start at its lower end, got {low_height_fraction!r} to "
                f"{high_height_fraction!r}."
            )
        span = high_height_fraction - low_height_fraction
        if span <= cls.BOUNDARY_TOLERANCE:
            return cls.height_weights(low_height_fraction, number_of_layers)
        breaks = [low_height_fraction]
        for layer in range(1, number_of_layers + 1):
            center = (layer - 0.5) / number_of_layers
            if low_height_fraction + cls.BOUNDARY_TOLERANCE < center < high_height_fraction - cls.BOUNDARY_TOLERANCE:
                breaks.append(center)
        breaks.append(high_height_fraction)
        accum = [0.0] * number_of_layers
        for left, right in zip(breaks[:-1], breaks[1:], strict=True):
            seg_frac = (right - left) / span
            for layer, weight in cls.height_weights(0.5 * (left + right), number_of_layers):
                accum[layer - 1] += seg_frac * weight
        return tuple((idx + 1, weight) for idx, weight in enumerate(accum) if weight > 0.0)

    @staticmethod
    def through_flows(
        *,
        number_of_layers: int,
        coil_ports: Sequence[CoilPorts],
        coil_flows_kg_per_s: Sequence[float],
        tap_draw_kg_per_s: float,
    ) -> Tuple[float, ...]:
        """Return the net upward mass flow across each internal boundary ``(k, k+1)`` for ``k = 1..N-1``, in kg/s.

        Positive values flow upward (layer ``k`` to ``k+1``); negative values flow downward (layer ``k+1`` to ``k``).
        The tap moves ``tap_draw_kg_per_s`` upward across every boundary. Every layer keeps its mass, so a coil moves across
        a boundary what enters below it less what leaves below it: ``m_c (sum of the inlet weights - sum of the outlet
        weights)`` of the layers ``1..k``. For example, 1 kg/s in ten layers with the inlet at 0.7, half in layer 7 and half
        in layer 8, and the outlet in layer 5 moves 1 kg/s down from layer 7 to 6 and from 6 to 5, and 0.5 kg/s from 8 to
        7. A coil with its inlet and its outlet at the same height moves nothing.

        Args:
            number_of_layers: Number of layers ``N >= 2``.
            coil_ports: The inlet and the outlet of each coil, as weights of the layers.
            coil_flows_kg_per_s: Non-negative mass flow rate of each coil, in kg/s.
            tap_draw_kg_per_s: Non-negative tap hot-water draw rate, in kg/s.

        Returns:
            Tuple of length ``N - 1`` with the net upward flow across boundary ``k / k+1`` at index ``k - 1``.

        Raises:
            ValueError: If there is not one flow per coil.
            NegativeMassFlowError: If a coil flow or the tap draw is negative or NaN.
        """
        if len(coil_ports) != len(coil_flows_kg_per_s):
            raise ValueError(
                f"coil_ports length ({len(coil_ports)}) must match coil_flows_kg_per_s length "
                f"({len(coil_flows_kg_per_s)})."
            )
        if not tap_draw_kg_per_s >= 0.0:
            raise hydronics.NegativeMassFlowError(
                f"tap_draw_kg_per_s must be >= 0 kg/s, got {tap_draw_kg_per_s!r}."
            )
        for flow in coil_flows_kg_per_s:
            if not flow >= 0.0:
                raise hydronics.NegativeMassFlowError(f"A coil mass flow must be >= 0 kg/s, got {flow!r}.")

        flows = [tap_draw_kg_per_s] * (number_of_layers - 1)
        for ports, flow in zip(coil_ports, coil_flows_kg_per_s, strict=True):
            if flow == 0.0 or ports.inlet_weights == ports.outlet_weights:
                continue
            net_layer_source = [0.0] * number_of_layers
            for layer, weight in ports.inlet_weights:
                net_layer_source[layer - 1] += flow * weight
            for layer, weight in ports.outlet_weights:
                net_layer_source[layer - 1] -= flow * weight
            # above the coil's highest layer the sum is 0 but for rounding, so it ends there
            coil_layers = [layer for layer, _ in (*ports.inlet_weights, *ports.outlet_weights)]
            running = 0.0
            for boundary_idx in range(min(coil_layers) - 1, max(coil_layers) - 1):
                running += net_layer_source[boundary_idx]
                flows[boundary_idx] += running
        return tuple(flows)

    @classmethod
    def layer_outflows_kg_per_s(
        cls,
        *,
        number_of_layers: int,
        coil_ports: Sequence[CoilPorts],
        coil_flows_kg_per_s: Sequence[float],
        tap_draw_kg_per_s: float,
    ) -> Tuple[float, ...]:
        """Return the total mass flow leaving each layer ``1..N`` (coils, tap and boundary through-flows), in kg/s."""
        net_flows = cls.through_flows(
            number_of_layers=number_of_layers,
            coil_ports=coil_ports,
            coil_flows_kg_per_s=coil_flows_kg_per_s,
            tap_draw_kg_per_s=tap_draw_kg_per_s,
        )
        outflows = [0.0] * number_of_layers
        for ports, flow in zip(coil_ports, coil_flows_kg_per_s, strict=True):
            if flow == 0.0:
                continue
            for layer, weight in ports.outlet_weights:
                outflows[layer - 1] += flow * weight
        outflows[-1] += tap_draw_kg_per_s
        for boundary_idx, net_flow in enumerate(net_flows):
            if net_flow > 0.0:
                outflows[boundary_idx] += net_flow
            elif net_flow < 0.0:
                outflows[boundary_idx + 1] += -net_flow
        return tuple(outflows)

    @staticmethod
    def explicit_layer_balance(
        *,
        temperatures_c: Sequence[float],
        coil_ports: Sequence[CoilPorts],
        coil_streams: Sequence[hydronics.Inflow],
        tap_draw_kg_per_s: float,
        mains_water_temperature_c: float,
        through_flows_kg_per_s: Sequence[float],
        layer_loss_coefficients_w_per_k: Sequence[float],
        interlayer_conductance_w_per_k: float,
        t_amb_c: float,
        substep_dt_s: float,
        layer_heat_capacity_j_per_k: float,
    ) -> Tuple[float, ...]:
        """Advance all layers by one explicit upwind sub-step of length ``substep_dt_s`` (before buoyancy merge).

        Implements §4.3:
        ``C_k (T*_k - T_k) = sum_s m_s c (T_s - T_k) tau + UA_cond (T_{k+1} - T_k) tau + UA_cond (T_{k-1} - T_k) tau
        - UA_k (T_k - T_amb) tau``. A term of a neighbour that does not exist, below layer 1 or above layer ``N``, is left out.
        A coil's supply enters every layer of its inlet with that layer's share: 0.2 kg/s into ``((7, 0.5), (8, 0.5))`` is a
        stream of 0.1 kg/s in layer 7 and one in layer 8.

        Args:
            temperatures_c: Layer temperatures at the start of the sub-step, bottom to top, in °C.
            coil_ports: The inlet and the outlet of each coil, as weights of the layers; only the inlets count here.
            coil_streams: Supply stream of each coil, in the order of ``coil_ports``.
            tap_draw_kg_per_s: Hot water the tap lets out, which mains water refills at the bottom, in kg/s, at least 0.
            mains_water_temperature_c: Temperature of that refill, in °C.
            through_flows_kg_per_s: Net upward flow across each of the ``N - 1`` boundaries (:meth:`through_flows`), in kg/s.
            layer_loss_coefficients_w_per_k: Standby loss coefficient of each layer, in W/K.
            interlayer_conductance_w_per_k: Conductance between two neighbouring layers, in W/K.
            t_amb_c: Temperature of the tank's surroundings, in °C.
            substep_dt_s: Length of the sub-step, in s.
            layer_heat_capacity_j_per_k: Heat capacity of one layer, in J/K.

        Returns:
            Tuple of length ``N`` with pre-merge temperatures ``T*_1 .. T*_N``, in °C.
        """
        n_layers = len(temperatures_c)
        coil_inflows: List[List[hydronics.Inflow]] = [[] for _ in range(n_layers)]
        for ports, stream in zip(coil_ports, coil_streams, strict=True):
            if stream.mass_flow_kg_per_s > 0.0:
                for layer, weight in ports.inlet_weights:
                    coil_inflows[layer - 1].append(hydronics.Inflow(stream.mass_flow_kg_per_s * weight, stream.temperature_c))
        next_temps: List[float] = [0.0] * n_layers
        for idx in range(n_layers):
            t_k = temperatures_c[idx]
            energy_terms: List[float] = [
                hydronics.circuit_power_w(
                    mass_flow_kg_per_s=inflow.mass_flow_kg_per_s, t_supply_c=inflow.temperature_c, t_return_c=t_k
                )
                * substep_dt_s
                for inflow in coil_inflows[idx]
            ]
            if idx == 0 and tap_draw_kg_per_s > 0.0:
                energy_terms.append(
                    hydronics.circuit_power_w(
                        mass_flow_kg_per_s=tap_draw_kg_per_s,
                        t_supply_c=mains_water_temperature_c,
                        t_return_c=t_k,
                    )
                    * substep_dt_s
                )
            if idx > 0:
                flow_from_below = through_flows_kg_per_s[idx - 1]
                if flow_from_below > 0.0:
                    energy_terms.append(
                        hydronics.circuit_power_w(
                            mass_flow_kg_per_s=flow_from_below,
                            t_supply_c=temperatures_c[idx - 1],
                            t_return_c=t_k,
                        )
                        * substep_dt_s
                    )
                if interlayer_conductance_w_per_k > 0.0:
                    energy_terms.append(
                        interlayer_conductance_w_per_k * (temperatures_c[idx - 1] - t_k) * substep_dt_s
                    )
            if idx < n_layers - 1:
                flow_across_top = through_flows_kg_per_s[idx]
                if flow_across_top < 0.0:
                    energy_terms.append(
                        hydronics.circuit_power_w(
                            mass_flow_kg_per_s=-flow_across_top,
                            t_supply_c=temperatures_c[idx + 1],
                            t_return_c=t_k,
                        )
                        * substep_dt_s
                    )
                if interlayer_conductance_w_per_k > 0.0:
                    energy_terms.append(
                        interlayer_conductance_w_per_k * (temperatures_c[idx + 1] - t_k) * substep_dt_s
                    )
            energy_terms.append(-layer_loss_coefficients_w_per_k[idx] * (t_k - t_amb_c) * substep_dt_s)
            next_temps[idx] = t_k + math.fsum(energy_terms) / layer_heat_capacity_j_per_k
        return tuple(next_temps)

    @staticmethod
    def buoyancy_merge(temperatures_c: Sequence[float]) -> Tuple[float, ...]:
        """Mix thermally inverted layers (warmer below colder) to their equal-mass mean until monotone (§4.3).

        Uses pool-adjacent-violators from bottom to top: at most ``N - 1`` block merges, preserving
        ``sum(temperatures_c)`` to float precision and leaving an already monotone profile bit-for-bit untouched.

        Args:
            temperatures_c: Layer temperatures from bottom (layer 1) to top (layer N), in °C.

        Returns:
            Monotone non-decreasing tuple of layer temperatures, in °C.
        """
        temps = tuple(temperatures_c)
        if all(map(operator.le, temps, temps[1:])):
            return temps
        # Each block is (start_idx, end_idx_exclusive, block_mean_c).
        blocks: List[Tuple[int, int, float]] = []
        for idx, temp_c in enumerate(temps):
            start = idx
            end = idx + 1
            mean_c = temp_c
            while blocks and blocks[-1][2] > mean_c:
                prev_start, _, _ = blocks.pop()
                start = prev_start
                mean_c = math.fsum(temps[start:end]) / (end - start)
            blocks.append((start, end, mean_c))
        merged: List[float] = []
        for start, end, mean_c in blocks:
            merged.extend([mean_c] * (end - start))
        return tuple(merged)

    def max_courant_number(self, *, coil_flows_kg_per_s: Sequence[float], demand_kg_per_s: float) -> float:
        """Return the worst-case layer Courant number ``max_k Co_k`` over the full step for any valve draw in ``[0, m_d]``.

        Because layer outflows are convex in the momentary tap draw ``m_hot in [0, demand_kg_per_s]`` (a tap draw
        moves water upward while charging coils move water downward), the maximum outflow of every layer over
        ``m_hot in [0, demand_kg_per_s]`` is attained at either ``m_hot = 0`` or ``m_hot = demand_kg_per_s``.

        Args:
            coil_flows_kg_per_s: The mass flow of each coil, in kg/s, at least 0.
            demand_kg_per_s: The household's warm-water demand, in kg/s, at least 0.

        Returns:
            The largest number of layer masses that leave one layer over the step; 0 if and only if every coil flow and
            the demand are 0. A demand counts in full, also when the tank is too cold for the valve to let water out.

        Raises:
            ValueError: If there is not one flow per coil.
            NegativeMassFlowError: If a coil flow is negative or NaN.
            NegativeDemandError: If the demand is negative or NaN.
        """
        if not demand_kg_per_s >= 0.0:
            raise hydronics.NegativeDemandError(f"demand_kg_per_s must be >= 0 kg/s, got {demand_kg_per_s!r}.")
        outflows_no_tap = self.layer_outflows_kg_per_s(
            number_of_layers=self.number_of_layers,
            coil_ports=self.coil_ports,
            coil_flows_kg_per_s=coil_flows_kg_per_s,
            tap_draw_kg_per_s=0.0,
        )
        if demand_kg_per_s == 0.0:
            max_outflow = max(outflows_no_tap)
        else:
            outflows_full_tap = self.layer_outflows_kg_per_s(
                number_of_layers=self.number_of_layers,
                coil_ports=self.coil_ports,
                coil_flows_kg_per_s=coil_flows_kg_per_s,
                tap_draw_kg_per_s=demand_kg_per_s,
            )
            max_outflow = max(*outflows_no_tap, *outflows_full_tap)
        return max_outflow * self.dt_s / self.layer_mass_kg

    def number_of_substeps(self, *, max_courant_number: float, largest_earlier_number_of_substeps: int = 1) -> int:
        """Return the sub-step count ``n`` of the combined rule (§4.4, D1).

        * ``n = 1`` if every coil flow and the demand are 0, i.e. ``max_courant_number == 0`` (such a pass ignores ``n_max``).
        * Otherwise ``n = max(ceil(dt_s / 60 s), ceil(max_k Co_k), largest_earlier_number_of_substeps)``.

        For example, 13.4 layer masses over 900 s give 15 sub-steps, 18.1 give 19.

        Args:
            max_courant_number: The largest layer Courant number over the step (:meth:`max_courant_number`).
            largest_earlier_number_of_substeps: The largest ``n`` of the step's earlier passes, at least 1.

        Returns:
            The number of sub-steps, at least 1.

        Raises:
            ValueError: If ``largest_earlier_number_of_substeps`` is not an integer of at least 1.
        """
        if not _is_plain_int(largest_earlier_number_of_substeps) or largest_earlier_number_of_substeps < 1:
            raise ValueError(
                f"largest_earlier_number_of_substeps must be an integer >= 1, "
                f"got {largest_earlier_number_of_substeps!r}."
            )
        if max_courant_number == 0.0:
            return 1
        floor_n = math.ceil(self.dt_s / self.LONGEST_SUBSTEP_IN_SECONDS)
        return max(floor_n, math.ceil(max_courant_number), largest_earlier_number_of_substeps)

    def step(
        self,
        *,
        t0_c_per_layer: Sequence[float],
        coil_streams: Sequence[hydronics.Inflow],
        demand_kg_per_s: float,
        t_amb_c: float,
        largest_earlier_number_of_substeps: int = 1,
    ) -> LayerStep:
        """Integrate the stratified tank over one simulation step of length ``dt_s`` using the combined rule.

        Args:
            t0_c_per_layer: Start-of-step layer temperatures from bottom (layer 1) to top (layer N), in °C.
            coil_streams: Supply stream (mass flow and temperature) for each coil in ``self.coil_ports``.
            demand_kg_per_s: Household warm-water demand at ``tap_temperature_c``, in kg/s, >= 0.
            t_amb_c: Temperature of the tank's surroundings, in °C.
            largest_earlier_number_of_substeps: Running maximum ``n_max`` of earlier passes in the same step (>= 1).

        Returns:
            :class:`LayerStep` with end temperatures, sub-step-mean coil returns, heats, tap outputs, loss, stored
            energy change, sub-step count ``n`` and worst-case Courant number.

        Raises:
            ValueError: If there is not one start temperature per layer and one stream per coil, or if
                ``largest_earlier_number_of_substeps`` is not an integer of at least 1.
            NegativeMassFlowError: If a coil flow is negative or NaN.
            NegativeDemandError: If the demand is negative or NaN.
        """
        t0_tuple = tuple(t0_c_per_layer)
        if len(t0_tuple) != self.number_of_layers:
            raise ValueError(
                f"Expected {self.number_of_layers} layer temperatures, got {len(t0_tuple)}."
            )
        streams = tuple(coil_streams)
        if len(streams) != len(self.coil_ports):
            raise ValueError(
                f"Expected {len(self.coil_ports)} coil streams, got {len(streams)}."
            )
        coil_flows = tuple(stream.mass_flow_kg_per_s for stream in streams)
        max_co = self.max_courant_number(coil_flows_kg_per_s=coil_flows, demand_kg_per_s=demand_kg_per_s)
        n_substeps = self.number_of_substeps(
            max_courant_number=max_co, largest_earlier_number_of_substeps=largest_earlier_number_of_substeps
        )
        substep_dt_s = self.dt_s / n_substeps

        current = t0_tuple
        outlet_weights_per_coil = tuple(ports.outlet_weights for ports in self.coil_ports)
        outlet_temp_samples: Tuple[List[float], ...] = tuple([] for _ in self.coil_ports)
        tap_draw_samples: List[float] = []
        tap_heat_samples: List[float] = []
        unmet_fraction_samples: List[float] = []
        loss_samples: List[float] = []

        # Without a demand the coils alone move water, the same in every sub-step; a demand sets both in each sub-step.
        tap_draw_kg_per_s = 0.0
        substep_through_flows = self.through_flows(
            number_of_layers=self.number_of_layers,
            coil_ports=self.coil_ports,
            coil_flows_kg_per_s=coil_flows,
            tap_draw_kg_per_s=0.0,
        )

        for _ in range(n_substeps):
            for coil_idx, outlet_weights in enumerate(outlet_weights_per_coil):
                outlet_temp_samples[coil_idx].append(self.weighted_temperature(current, outlet_weights))

            if demand_kg_per_s > 0.0:
                valve = hydronics.mixing_valve_draw(
                    t_tank_c=current[-1],
                    t_warm_c=self.tap_temperature_c,
                    t_cold_c=self.mains_water_temperature_c,
                    demand_kg_per_s=demand_kg_per_s,
                )
                tap_draw_kg_per_s = valve.hot_water_kg_per_s
                tap_draw_samples.append(tap_draw_kg_per_s)
                unmet_fraction_samples.append(valve.unmet_fraction)
                tap_heat_samples.append(
                    hydronics.circuit_power_w(
                        mass_flow_kg_per_s=tap_draw_kg_per_s,
                        t_supply_c=current[-1],
                        t_return_c=self.mains_water_temperature_c,
                    )
                    * substep_dt_s
                )
                substep_through_flows = self.through_flows(
                    number_of_layers=self.number_of_layers,
                    coil_ports=self.coil_ports,
                    coil_flows_kg_per_s=coil_flows,
                    tap_draw_kg_per_s=tap_draw_kg_per_s,
                )

            loss_samples.append(
                math.fsum(
                    ua_k * (temp_c - t_amb_c)
                    for ua_k, temp_c in zip(self.layer_loss_coefficients_w_per_k, current, strict=True)
                )
                * substep_dt_s
            )

            next_raw = self.explicit_layer_balance(
                temperatures_c=current,
                coil_ports=self.coil_ports,
                coil_streams=streams,
                tap_draw_kg_per_s=tap_draw_kg_per_s,
                mains_water_temperature_c=self.mains_water_temperature_c,
                through_flows_kg_per_s=substep_through_flows,
                layer_loss_coefficients_w_per_k=self.layer_loss_coefficients_w_per_k,
                interlayer_conductance_w_per_k=self.interlayer_conductance_w_per_k,
                t_amb_c=t_amb_c,
                substep_dt_s=substep_dt_s,
                layer_heat_capacity_j_per_k=self.layer_heat_capacity_j_per_k,
            )
            current = self.buoyancy_merge(next_raw)

        coil_return_c_per_coil = tuple(math.fsum(samples) / n_substeps for samples in outlet_temp_samples)
        coil_heat_j_per_coil = tuple(
            hydronics.circuit_power_w(
                mass_flow_kg_per_s=stream.mass_flow_kg_per_s,
                t_supply_c=stream.temperature_c,
                t_return_c=t_ret_c,
            )
            * self.dt_s
            for stream, t_ret_c in zip(streams, coil_return_c_per_coil, strict=True)
        )
        if demand_kg_per_s > 0.0:
            tap_hot_water_kg_per_s = math.fsum(tap_draw_samples) / n_substeps
            tap_heat_j = math.fsum(tap_heat_samples)
            tap_unmet_fraction = math.fsum(unmet_fraction_samples) / n_substeps
            demand_heat_step_j = (
                hydronics.circuit_power_w(
                    mass_flow_kg_per_s=demand_kg_per_s,
                    t_supply_c=self.tap_temperature_c,
                    t_return_c=self.mains_water_temperature_c,
                )
                * self.dt_s
            )
            tap_unmet_heat_j = tap_unmet_fraction * demand_heat_step_j
        else:
            tap_hot_water_kg_per_s = 0.0
            tap_heat_j = 0.0
            tap_unmet_fraction = 0.0
            tap_unmet_heat_j = 0.0

        loss_j = math.fsum(loss_samples)
        stored_energy_change_j = self.layer_heat_capacity_j_per_k * math.fsum(
            t_end - t0 for t_end, t0 in zip(current, t0_tuple, strict=True)
        )
        return LayerStep(
            t_end_c_per_layer=current,
            coil_return_c_per_coil=coil_return_c_per_coil,
            coil_heat_j_per_coil=coil_heat_j_per_coil,
            tap_hot_water_kg_per_s=tap_hot_water_kg_per_s,
            tap_heat_j=tap_heat_j,
            tap_unmet_fraction=tap_unmet_fraction,
            tap_unmet_heat_j=tap_unmet_heat_j,
            loss_j=loss_j,
            stored_energy_change_j=stored_energy_change_j,
            number_of_substeps=n_substeps,
            max_courant_number=max_co,
        )
