"""Part load: the fraction of a coarse step a device runs, set by its L1 controller with a memoryless rule.

Above a step-length threshold (``SimulationParameters.part_load_above_seconds``, 600 s by default) a device that its
controller has switched on does not have to run the whole step: it runs only the fraction of the step, the part-load
ratio, that brings its store to the controller's target temperature by the end of the step (a circuit that draws
from a store, the largest fraction that keeps the store at or above a floor). At and below the threshold every device
runs whole steps, so a fine-step run is the reference without any adaptation. There the space-heating buffer is an
iterated mixed node (:class:`hisim.hydronics.MixedNode`) that sees its own temperature change within the step, and
every ratio is 1 (decision 23 of ``roadmap/hydronic_part_load_spec.md``).

None of the pieces of this module knows a particular component. Which rule a controller uses depends on the kind of
store its device charges or draws from:

* a step-mean store, the hot-water cylinder (:class:`hisim.hydronics.MixedNode`), uses :class:`PartLoadRule` and
  :class:`PartLoadControl` (decision 11 of ``roadmap/hydronic_part_load_spec.md``): the boiler's hot-water charge and
  the solar collector's pump;
* a start-of-step store, the space-heating buffer above the threshold
  (:meth:`hisim.components.simple_water_storage.SimpleHotWaterStorage.start_of_step_node_step`), uses
  :class:`StartOfStepPartLoadRule` (decisions 21 and 22): the boiler's and the heat pump's space-heating charge and the
  heat distribution system's circuit. The heat pump, an on/off boiler and the distribution circuit apply it through
  :class:`StartOfStepPartLoadControl` and set the fraction of the step their device runs, a generator at full power; a
  modulating boiler's controller calls the rule itself and sets the control signal that lands the buffer for the whole
  step, and a fraction only below its burner's minimal power (decision 21 as amended on 2026-12-01 and 2026-12-05).
  Both kinds of store publish their end temperature without each circuit. A start-of-step store's end temperature is
  linear in each circuit's heat draw (and therefore in its ratio for circuits without a pipe-water store, while a
  distribution circuit with pipe water maps the allowed draw to its running fraction), which makes its rules exact; a
  step-mean store's is slightly curved, so its rule is iterated.

The pieces:

* :class:`PartLoadRule` is the pure rule for a step-mean store: from the actual ratio the device ran with, the store's
  temperatures at the start and at the end of the step and its end temperature without the device's circuit it returns
  the requested ratio for the next pass. It remembers nothing; the simulator's passes iterate it like any other
  component's law.
* :class:`PartLoadControl` is the part of an L1 controller that reads the store's end-of-step temperature, its end
  temperature without the device's circuit and the actual ratio its device reports, applies :class:`PartLoadRule` and
  publishes the requested ratio and the target it aims at.
* :class:`StartOfStepPartLoadRule` holds the exact rules for a start-of-step store: the control signal and the requested
  ratio of a generator that end the store at its target (``raising_signal_and_ratio``; a generator that runs only at
  full power gets signal 1 and sets the ratio) and the largest requested ratio of a circuit that lowers the store to a
  target or a floor (``lowering_ratio``: the distribution circuit's floor, or the cooling target of a heat pump that
  cools the buffer). Both solve the same line: the share run times the change needed over the change measured. Each
  lands in one pass once the store's other circuits' actual ratios stand; the circuit ends of one store read each
  other's actual ratios of the pass before and settle together within a few passes. A controller that
  finds the signal-step itself splits it with ``signal_and_ratio``, as the air conditioner's controller does.
* :class:`StartOfStepPartLoadControl` is the part of an L1 controller that reads a start-of-step store's end
  temperature, its end temperature without the device's circuit and the actual ratio the device reports, applies one
  of those rules and publishes the requested ratio (and, for a generator, the target).
* :class:`PartLoadCommand` is the part of a device that reads the requested ratio its controller commands and reports
  the actual ratio it ran with; devices on either kind of store use it.
* :class:`PartLoadRunTimeEstimator` turns the share of a step a device ran into its run time and its starts
  (:class:`StepRunTimeAndStarts`), and :class:`OperatingTimeAndStartsOutputs` publishes both and sums them to KPIs; the
  boiler's burner and the solar pump use them.

Terms:

* **Part-load ratio**: the fraction of a step a device runs at full load, from 0 to 1. A device that runs a fraction
  of the step at full load publishes the averaged flow, the full-load flow times the ratio, at its full-load supply
  temperature, and books the ratio times its full-load heat. Every part-load ratio is a requested or an actual one,
  and the two have their own ports and names throughout.
* **Requested ratio**: the part-load ratio an L1 controller commands its device to run in a pass. The controller
  publishes it as an output (for example ``RequestedPartLoadRatioDhw``) and the device reads it as an input.
* **Actual ratio**: the part-load ratio the device actually ran with in a pass. The device publishes it as an output
  (for example ``ActualPartLoadRatioDhw``) and its controller reads it as an input. It is the requested ratio while
  the device follows its controller, the ratio that draws the heat the controller allows in a pass in which the draw of
  a circuit whose store is held at its floor changed (:meth:`PartLoadCommand.draw_budget_in_watt`), 1 when the device
  itself enforces a whole-step run against its controller (a minimum running time kept inside the device, as the
  boiler's is), and 0 while it does not run.
* **Target band**: the end-of-step temperatures the rule accepts, from the target to the target plus
  :attr:`PartLoadRule.TARGET_BAND_IN_KELVIN`. Landing at or just above the target makes the controller end the charge
  on the next step, as a fine-step run does.
"""

import math
from dataclasses import dataclass
from typing import ClassVar, List, NamedTuple, Optional, Sequence, Tuple

import pandas as pd

from hisim import loadtypes as lt
from hisim.component import Component, ComponentInput, ComponentOutput, SingleTimeStepValues
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass


class PartLoadRule:
    """The rule an L1 controller sets its device's requested ratio by, from the store's temperatures and actual ratio.

    The store publishes the end temperature it would have without the device's circuit, ``T_wo``: the same step with
    that circuit's flow at 0 and everything else (the tap draw, the standby loss, the other circuits) as in this pass.
    That is its end temperature at ratio 0, so the line from ``(0, T_wo)`` through ``(r_actual, T_end)`` gives the next
    requested ratio where it meets the aim, the middle of the target band:

    ``r_next = r_actual * (T_aim - T_wo) / (T_end - T_wo)``, clamped to [0, 1].

    Its fixed point is ``T_end = T_aim``. Every end temperature inside the band is accepted as it is, so the actual ratio
    is kept. Example: a tank from 58.4 °C that ends at 63.5 °C with the whole step and at 57.6 °C without the device
    gets ``(60.025 - 57.6) / (63.5 - 57.6) = 0.411``. Why not the start temperature as the point at ratio 0: a draw that takes
    more than the rise the step still needs then makes the ratio alternate between 1 and a small value.

    The cases the line cannot answer are decided explicitly (:meth:`next_part_load_ratio`).

    Several devices on one store each apply the rule with their own target; none is ranked. A backup that aims at 60 °C
    gives way as soon as a collector that aims at 80 °C reaches the 60 °C alone. Two devices with the same target do not
    settle once both together reach it: each takes the other's share of the same pass as given, so both change their
    ratio in every pass, between 0 and 1 where each alone reaches the target. The same holds for different targets that
    each device could reach alone.

    The rule is a pure function of its arguments and keeps nothing between passes. Why: a component must be safe to
    iterate, its ``i_simulate`` a function of its inputs and its saved state only, so the simulator's plain iteration
    finds the ratio as it finds every other value of the step.
    """

    #: How far above its target a store may end the step for the rule to keep the ratio, in K. A one-minute run
    #: overshoots its target by about 0.2 K in the minute in which its controller sees it; the band stays below that,
    #: and wide against the float noise of the store's own iteration, so an accepted ratio stays accepted while the
    #: rest of the step converges.
    TARGET_BAND_IN_KELVIN: ClassVar[float] = 0.05

    @classmethod
    def aim_temperature_in_celsius(cls, target_temperature_in_celsius: float) -> float:
        """Return the end-of-step temperature the rule aims at, the middle of the target band, in °C.

        For example, a 60 °C target gives an aim of 60.025 °C. Aiming at the middle keeps a ratio that lands near the
        aim inside the band while the rest of the step converges.

        Args:
            target_temperature_in_celsius: The controller's target, in °C.

        Returns:
            The target plus half the band, in °C.
        """
        return target_temperature_in_celsius + cls.TARGET_BAND_IN_KELVIN / 2.0

    @classmethod
    def next_part_load_ratio(
        cls,
        *,
        actual_ratio: float,
        start_temperature_in_celsius: float,
        end_temperature_in_celsius: float,
        end_temperature_without_circuit_in_celsius: float,
        target_temperature_in_celsius: float,
    ) -> float:
        """Return the requested ratio for the next pass, from the actual ratio and the store's temperatures.

        The cases, in this order, the first that applies deciding:

        | case | next requested ratio |
        |---|---|
        | the store starts at or above the target | 0 |
        | the store ends at or above the target without the circuit | 0 |
        | the store ends inside the target band | the actual ratio, unchanged |
        | the circuit brought nothing: the store ends no warmer than without it | 1 |
        | the device ran nothing and the store ends below the target | 1 |
        | otherwise | ``r_actual (T_aim - T_wo) / (T_end - T_wo)``, clamped to [0, 1] |

        Example: with a 60 °C target, a tank from 58.4 °C that ends at 57.6 °C without the device gets 0.411 after a
        whole step that ended at 63.5 °C, and keeps its actual ratio after one that ended at 60.03 °C.

        Args:
            actual_ratio: The part-load ratio the device reports it ran with, from 0 to 1.
            start_temperature_in_celsius: The store's temperature at the start of the step, in °C.
            end_temperature_in_celsius: The store's temperature at the end of the step, as the controller reads it in
                this pass, in °C.
            end_temperature_without_circuit_in_celsius: The store's end temperature without this device's circuit, as
                read in the same pass, in °C.
            target_temperature_in_celsius: The store temperature at which the controller ends its device's charge,
                in °C.

        Returns:
            The requested ratio to publish, from 0 to 1.

        Raises:
            ValueError: If the actual ratio lies outside [0, 1] or is NaN.
        """
        cls.validated_ratio(actual_ratio, "The part-load rule's actual ratio")
        if start_temperature_in_celsius >= target_temperature_in_celsius:
            return 0.0
        if end_temperature_without_circuit_in_celsius >= target_temperature_in_celsius:
            return 0.0
        deviation_in_kelvin = end_temperature_in_celsius - target_temperature_in_celsius
        if 0.0 <= deviation_in_kelvin <= cls.TARGET_BAND_IN_KELVIN:
            return actual_ratio
        rise_in_kelvin = end_temperature_in_celsius - end_temperature_without_circuit_in_celsius
        if rise_in_kelvin <= 0.0:
            return 1.0
        if actual_ratio == 0.0 and deviation_in_kelvin < 0.0:
            return 1.0
        needed_in_kelvin = cls.aim_temperature_in_celsius(target_temperature_in_celsius) - end_temperature_without_circuit_in_celsius
        return min(1.0, max(0.0, actual_ratio * needed_in_kelvin / rise_in_kelvin))

    @staticmethod
    def validated_ratio(value: float, name: str) -> float:
        """Return a part-load ratio as a float after checking that it lies from 0 to 1, naming it otherwise.

        Every place that reads or publishes a ratio (the rule's actual ratio, the actual ratio a device reports, the
        requested ratio a controller commands) checks it the same way, so a device or wiring error stops the step with
        one message.
        For example, ``validated_ratio(0.4, "x")`` returns 0.4 and ``validated_ratio(1.2, "x")`` raises.

        Args:
            value: The ratio to check.
            name: What the ratio is, for the message, for example the full name of the port it was read from.

        Returns:
            The ratio as a float, from 0 to 1.

        Raises:
            ValueError: If the ratio is NaN or lies outside [0, 1].
        """
        ratio = float(value)
        if not 0.0 <= ratio <= 1.0:
            raise ValueError(f"{name}: a part-load ratio is a fraction from 0 to 1, not {ratio}.")
        return ratio


class PartLoadControl:
    """The part of an L1 controller that commands its device's requested part-load ratio and publishes its target.

    The controller decides as before whether its device runs; this part decides how much of the step it runs. It adds
    five channels to the controller: inputs for the store's end-of-step temperature, for its end-of-step temperature
    without the device's circuit and for the actual ratio the device reports it ran with, and outputs for the requested
    ratio and for the target temperature the requested ratio aims at, the temperature at which the controller ends the
    charge. As its requested ratio the controller publishes:

    * 0 while it does not run its device;
    * exactly 1 at and below the part-load threshold while it runs its device;
    * above the threshold, the ratio :class:`PartLoadRule` gives for the actual ratio and the store's temperatures
      (:meth:`publish`); under ``force_convergence`` the actual ratio itself (:meth:`publish_held`), so the device keeps
      what it ran and the iteration stops moving.

    The controller calls :meth:`publish` in every unforced pass and :meth:`publish_held` in every forced one.

    The part holds no state: everything it publishes follows from the inputs of the pass.
    """

    def __init__(
        self,
        controller: Component,
        *,
        end_temperature_input_name: str,
        end_temperature_without_circuit_input_name: str,
        actual_ratio_input_name: str,
        requested_ratio_output_name: str,
        target_output_name: str,
        device_description: str,
        controls_a_store: bool = True,
    ) -> None:
        """Add the two end-temperature inputs, the actual-ratio input and the requested-ratio and target outputs.

        Args:
            controller: The L1 controller this part belongs to; its simulation parameters decide the threshold.
            end_temperature_input_name: The field name of the input that reads the store temperature to be controlled at the
                end of the step, for a backup's hot-water charge the tank's charge-control temperature.
            end_temperature_without_circuit_input_name: The field name of the input that reads the same temperature
                without the device's own circuit.
            actual_ratio_input_name: The field name of the input that reads the actual ratio the device ran with.
            requested_ratio_output_name: The field name of the requested-ratio output.
            target_output_name: The field name of the target temperature output.
            device_description: How the output descriptions name the device and its store, for example "the boiler's
                hot-water charge".
            controls_a_store: Whether the controller is configured with the store, so the three inputs must be wired.
                A controller configured without it still publishes the requested ratio, always 0, for its device.
        """
        self.runs_part_load: bool = controller.my_simulation_parameters.runs_part_load()
        self.end_temperature_channel: ComponentInput = controller.add_input(
            controller.component_name,
            end_temperature_input_name,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            controls_a_store,
        )
        self.end_temperature_without_circuit_channel: ComponentInput = controller.add_input(
            controller.component_name,
            end_temperature_without_circuit_input_name,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            controls_a_store,
        )
        self.actual_ratio_channel: ComponentInput = controller.add_input(
            controller.component_name,
            actual_ratio_input_name,
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            controls_a_store,
        )
        self.requested_ratio_channel: ComponentOutput = controller.add_output(
            controller.component_name,
            requested_ratio_output_name,
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            output_description=(
                f"The requested part-load ratio of {device_description}, which the controller commands: the fraction "
                "of the step it is to run at full load. 0 while it does not run, 1 for the whole step (always at and "
                "below the part-load threshold); above the threshold the ratio that ends the store's step at the "
                "target."
            ),
        )
        self.target_channel: ComponentOutput = controller.add_output(
            controller.component_name,
            target_output_name,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                f"The store temperature at which the controller ends {device_description}. Above the part-load "
                "threshold the requested ratio is set so that the store ends the step at it or just above it (within "
                "the rule's target band), except on a step the simulator forces to converge."
            ),
        )

    def publish(
        self,
        stsv: SingleTimeStepValues,
        *,
        device_runs: bool,
        start_temperature_in_celsius: float,
        target_temperature_in_celsius: float,
    ) -> float:
        """Publish the requested ratio and the target temperature of an unforced pass, and return the requested ratio.

        The requested ratio is 0 while the device does not run, 1 at and below the threshold while it runs, and above
        the threshold :meth:`PartLoadRule.next_part_load_ratio` of the actual ratio and the store's two end temperatures
        read in this pass. For example, a running boiler at 900 s whose tank started at 58.4 °C, is read at 63.5 °C after
        a whole step and would be at 57.6 °C without the boiler gets 0.411.

        Args:
            stsv: The step's values, to read the inputs from and to write the outputs to.
            device_runs: Whether the controller has its device running in this pass.
            start_temperature_in_celsius: The store's temperature at the start of the step, which the controller
                reads to decide, in °C.
            target_temperature_in_celsius: The store temperature at which the controller ends the charge, in °C.

        Returns:
            The published requested ratio, from 0 to 1.
        """
        stsv.set_output_value(self.target_channel, target_temperature_in_celsius)
        requested_ratio = self.next_requested_ratio(
            stsv,
            device_runs=device_runs,
            start_temperature_in_celsius=start_temperature_in_celsius,
            target_temperature_in_celsius=target_temperature_in_celsius,
        )
        stsv.set_output_value(self.requested_ratio_channel, requested_ratio)
        return requested_ratio

    def next_requested_ratio(
        self,
        stsv: SingleTimeStepValues,
        *,
        device_runs: bool,
        start_temperature_in_celsius: float,
        target_temperature_in_celsius: float,
    ) -> float:
        """Return the requested ratio of an unforced pass without publishing it; :meth:`publish` publishes it.

        A controller that keeps its decision in a state (:class:`hisim.explicit_state_controller.ExplicitStateController`)
        computes the requested ratio here in its ``decide`` and writes it in its ``publish``. The requested ratio is the
        one :meth:`publish` describes; for example 0.0 while the device does not run.

        Args:
            stsv: The step's values, to read the inputs from.
            device_runs: Whether the controller has its device running in this pass.
            start_temperature_in_celsius: The store's temperature at the start of the step, in °C.
            target_temperature_in_celsius: The store temperature at which the controller ends the charge, in °C.

        Returns:
            The requested ratio, from 0 to 1.
        """
        if not device_runs:
            return 0.0
        if not self.runs_part_load:
            return 1.0
        return PartLoadRule.next_part_load_ratio(
            actual_ratio=self.actual_ratio(stsv),
            start_temperature_in_celsius=start_temperature_in_celsius,
            end_temperature_in_celsius=stsv.get_input_value(self.end_temperature_channel),
            end_temperature_without_circuit_in_celsius=stsv.get_input_value(self.end_temperature_without_circuit_channel),
            target_temperature_in_celsius=target_temperature_in_celsius,
        )

    def publish_held(self, stsv: SingleTimeStepValues) -> None:
        """Publish the requested-ratio output of a forced pass: above the threshold, the actual ratio.

        Above the threshold this writes the actual ratio, the one the device reports it ran with, on the requested-ratio
        port. Why: the device then keeps running what it ran and the iteration stops moving; a device that did not run
        reports 0. In a forced pass the requested-ratio port therefore carries the actual ratio, not the rule's request
        (bead hisim-hydronics-fxix.30 names this; whether a forced pass should keep its request instead is decided
        separately). At and below the threshold the output keeps the value of the last unforced pass, as the
        controller's other outputs do, so a fine-step run computes exactly what it did without part load. The target
        output keeps its value either way.

        Args:
            stsv: The step's values, to read the actual ratio from and to write the requested-ratio output to.
        """
        if not self.runs_part_load:
            return
        stsv.set_output_value(self.requested_ratio_channel, self.actual_ratio(stsv))

    def actual_ratio(self, stsv: SingleTimeStepValues) -> float:
        """Return the actual ratio, the part-load ratio the device reports it ran with, as read in this pass.

        The device publishes it as an ordinary output, so the controller reads it like any other port quantity; a
        value outside [0, 1] means a device or a wiring error and stops the step.

        Args:
            stsv: The step's values.

        Returns:
            The actual ratio, from 0 to 1.

        Raises:
            ValueError: If the device reported a ratio outside [0, 1].
        """
        return PartLoadRule.validated_ratio(
            stsv.get_input_value(self.actual_ratio_channel), f"{self.actual_ratio_channel.fullname} (actual ratio)"
        )


class PartLoadCommand:
    """The part of a device that reads the requested ratio its L1 controller commands and reports the actual ratio.

    A device whose controller runs it reads the requested ratio and, below 1, runs only that fraction of the step at
    full load: it publishes the averaged flow and books the ratio times its full-load heat. It reports the actual ratio
    it ran with as an output, a port quantity its controller reads: the requested ratio while it follows its
    controller, the ratio that draws :meth:`draw_budget_in_watt` in a pass in which the draw of a circuit whose store is
    held at its floor changed, 1 for a run it enforces itself against its controller (a minimum running time kept inside the device,
    which runs the whole step), and 0 while it does not run.

    A device may declare the requested-ratio input optional, for a device that also runs without the controller that
    sends it; an unwired input requests the whole step (:meth:`requested_ratio`).
    """

    def __init__(
        self,
        device: Component,
        *,
        requested_ratio_input_name: str,
        actual_ratio_output_name: str,
        device_description: str,
        mandatory: bool = True,
    ) -> None:
        """Add the requested-ratio input and the actual-ratio output to ``device``.

        Args:
            device: The device that reads the requested ratio.
            requested_ratio_input_name: The field name of its requested-ratio input.
            actual_ratio_output_name: The field name of its actual-ratio output.
            device_description: How the output description names the device's run, for example "the boiler's
                hot-water charge".
            mandatory: Whether the requested-ratio input must be wired; an optional input that is not wired requests 1.
        """
        self.requested_ratio_channel: ComponentInput = device.add_input(
            device.component_name, requested_ratio_input_name, lt.LoadTypes.ANY, lt.Units.FRACTION, mandatory
        )
        self.actual_ratio_channel: ComponentOutput = device.add_output(
            device.component_name,
            actual_ratio_output_name,
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            output_description=(
                f"The actual part-load ratio {device_description} ran with in this step: the fraction of the step it "
                "ran at full load. 0 while it does not run, 1 for the whole step. It differs from the requested ratio "
                "where the device overrides its controller."
            ),
        )

    def requested_ratio(self, stsv: SingleTimeStepValues) -> float:
        """Return the requested ratio of this pass; 1, the whole step, while an optional input is unwired.

        Args:
            stsv: The step's values.

        Returns:
            The requested ratio, from 0 to 1.

        Raises:
            ValueError: If the controller sent a ratio outside [0, 1].
        """
        if self.requested_ratio_channel.source_output is None:
            return 1.0
        return PartLoadRule.validated_ratio(
            stsv.get_input_value(self.requested_ratio_channel), self.requested_ratio_channel.fullname
        )

    def publish_actual_ratio(self, stsv: SingleTimeStepValues, actual_ratio: float) -> None:
        """Publish the actual ratio, the part-load ratio the device ran with in this pass.

        Args:
            stsv: The step's values.
            actual_ratio: The ratio the device ran with, from 0 to 1.

        Raises:
            ValueError: If the ratio lies outside [0, 1].
        """
        stsv.set_output_value(
            self.actual_ratio_channel,
            PartLoadRule.validated_ratio(actual_ratio, f"{self.actual_ratio_channel.full_name} (actual ratio)"),
        )

    @staticmethod
    def draw_budget_in_watt(
        *,
        requested_ratio: float,
        previous_draw_in_watt: float,
        previous_actual_ratio: float,
        inlet_temperature_in_celsius: float,
        previous_inlet_temperature_in_celsius: float,
        force_convergence: bool,
    ) -> Optional[float]:
        """Return the heat a circuit whose store is held at its floor may draw in this pass, in W as a mean over the step.

        The controller finds a requested ratio between 0 and 1 from the store's fall in the previous pass, so the draw
        it allows is ``requested_ratio * previous_draw / previous_actual_ratio``. A circuit that would now draw another
        heat, usually because its valve moved, meets the allowed draw with another ratio than the requested one, and
        running that ratio at once saves the pass in which the controller would correct it. For example, a circuit that
        drew 3200 W with a ratio of 0.8 and is now asked for 0.75 may draw 3000 W; if its valve opened to 5000 W for the
        whole step, it runs the fraction that draws 3000 W (0.6 when pipe-water storage is unchanged, less while warming
        cold pipe water, more while cooling warm pipe water). In a settled step nothing moved, and the draw is the one
        of the requested ratio.

        In the first pass of a step the previous pass is the last one of the step before, for the controller's request as
        for the three previous values: all four describe the same draw, and the passes that follow replace them.

        Args:
            requested_ratio: The requested part-load ratio from the controller in this pass, from 0 to 1.
            previous_draw_in_watt: What the circuit drew from the store in the previous pass with its actual ratio, in W as
                a mean over the step: the heat it delivered and the heat its own water stored, finite.
            previous_actual_ratio: The ratio the circuit ran in the previous pass, from 0 to 1.
            inlet_temperature_in_celsius: The circuit's inlet temperature in this pass, in °C, finite.
            previous_inlet_temperature_in_celsius: The circuit's inlet temperature in the previous pass, in °C, finite.
            force_convergence: Whether the simulator forces the step to converge.

        Returns:
            The finite positive draw the controller allows in W; or None where the requested ratio holds as it is

            * at 0 and at 1: a ratio of 1 only says that the store allowed the whole previous draw, not how much more, so
              the controller limits a larger draw in the next pass. Holding the previous draw instead would keep a circuit
              that ran a fraction at it, also where the store now allows the whole step;
            * in a forced pass, in which the valve is held and the controller still limits the ratio to the store's floor;
            * when the inlet temperature moved since the previous pass by more than the simulator takes for unchanged
              (:attr:`~hisim.component.SingleTimeStepValues.CONVERGENCE_THRESHOLD`), since the previous draw then belongs to
              another supply. A store whose supply temperature moves with the draw, as a layered tank's does, seldom gets
              further;
            * after a pass in which the circuit drew nothing or gave heat back.

        Raises:
            ValueError: If ``requested_ratio`` or ``previous_actual_ratio`` lies outside [0, 1], or if
                ``previous_draw_in_watt``, ``inlet_temperature_in_celsius`` or
                ``previous_inlet_temperature_in_celsius`` is not finite.
        """
        validated_requested_ratio = PartLoadRule.validated_ratio(requested_ratio, "The requested part-load ratio")
        validated_previous_ratio = PartLoadRule.validated_ratio(previous_actual_ratio, "The previous actual part-load ratio")
        if not -math.inf < previous_draw_in_watt < math.inf:
            raise ValueError(f"previous_draw_in_watt must be finite, got {previous_draw_in_watt!r}.")
        if not (-math.inf < inlet_temperature_in_celsius < math.inf and -math.inf < previous_inlet_temperature_in_celsius < math.inf):
            raise ValueError(
                "inlet temperatures must be finite, got "
                f"inlet={inlet_temperature_in_celsius!r}, previous_inlet={previous_inlet_temperature_in_celsius!r}."
            )
        if force_convergence or not 0.0 < validated_requested_ratio < 1.0:
            return None
        inlet_change_in_kelvin = abs(inlet_temperature_in_celsius - previous_inlet_temperature_in_celsius)
        if not inlet_change_in_kelvin <= SingleTimeStepValues.CONVERGENCE_THRESHOLD:
            return None
        if not previous_draw_in_watt > 0.0 or not validated_previous_ratio > 0.0:
            return None
        return validated_requested_ratio * previous_draw_in_watt / validated_previous_ratio


class StartOfStepPartLoadRule:
    """The exact part-load rules for a circuit end of a start-of-step store: one that raises it, one that lowers it.

    A start-of-step store (:meth:`hisim.components.simple_water_storage.SimpleHotWaterStorage.start_of_step_node_step`)
    books every circuit on its start temperature, so the store's end temperature is linear in each circuit's heat draw.
    For circuits without a pipe-water store, heat draw is linear in the running fraction ``r``, so with the store's end
    temperature ``T_end``, its end temperature without that circuit ``T_wo`` and the actual ratio ``r_actual``, the end
    temperature at any ratio follows ``T_wo + r (T_end − T_wo) / r_actual`` and solving this line lands in one pass.
    For a distribution circuit with pipe water, the same ratio line defines the allowed heat draw, which the circuit
    maps to its running fraction through :meth:`PartLoadCommand.draw_budget_in_watt` and
    :meth:`hisim.components.heat_distribution_system.pipe_water_node.PipeWaterNode.running_fraction_for_draw` so it still lands on the store aim.
    :class:`PartLoadRule` draws the same line through the end temperatures of a step-mean store, whose rise flattens
    with the ratio, and needs a few passes.

    * :meth:`raising_signal_and_ratio`, for a generator: the control signal and the requested ratio that end the store
      at the aim, the middle of the target band. The store's rise follows the generator's signal-step, its signal
      times its ratio, so a generator that runs only at full power sets the ratio, and a modulating one sets the
      signal for the whole step and a ratio only below its minimal signal.
      A store that starts at or above the target is charged too, when its draws would take it below the target by the
      end of the step: the store does not see its own fall within the step, so waiting for the next step lets it run
      dry first.
    * :meth:`lowering_ratio`, for a circuit that cools the store: the largest requested ratio that keeps the store's
      end temperature at or above a target or a floor. The distribution circuit passes the room temperature a store
      below which could not heat; a heat pump cooling the buffer passes its cooling target.

    Example: a buffer that would end at 38 °C with a boiler's whole step and at 26 °C without it, with a 32 °C target,
    gets the ratio ``(32.025 − 26) / (38 − 26) = 0.502`` at full power. A buffer that would end at 12 °C with the distribution system's whole
    step and at 30 °C without it, with a 20 °C floor, gets ``(30 − 20) / (30 − 12) = 0.556`` for the distribution.

    Both rules are pure functions of their arguments; nothing is kept between passes.
    """

    @classmethod
    def raising_signal_and_ratio(
        cls,
        *,
        actual_signal: float,
        actual_ratio: float,
        end_temperature_in_celsius: float,
        end_temperature_without_circuit_in_celsius: float,
        target_temperature_in_celsius: float,
        minimal_signal: float,
    ) -> Tuple[float, float]:
        """Return the generator's control signal and requested ratio for the next pass: the pair that ends the store at the aim.

        The store books every circuit on its start temperature, so the generator raises the store's end temperature in
        proportion to its signal-step, the control signal ``s`` it runs at (its power over its maximal power) times the
        fraction ``r`` of the step it runs. With the signal ``s_actual`` and the ratio ``r_actual`` it reports it ran,
        the signal-step that ends the store at the aim ``T_aim`` (:meth:`PartLoadRule.aim_temperature_in_celsius`) is
        ``s_actual r_actual (T_aim − T_wo) / (T_end − T_wo)``. The rule splits it at the generator's minimal signal: at
        or above it the generator runs the whole step at that signal; below it, it runs at the minimal signal for the
        fraction of the step that gives the same signal-step.

        A generator that runs only at full power, an on/off boiler or a heat pump here, passes 1 as its actual signal
        and as its minimal signal; the signal is then 1 whenever it runs, and the ratio is the fraction of the step
        that lands the store. A modulating boiler passes the signal its burner reports it burnt at and its minimal
        power over its maximal power; it then runs whole steps at the landing signal, and parts of steps only below
        its minimal power.

        The cases, the first that applies deciding:

        | case | signal, ratio |
        |---|---|
        | the store ends at or above the target without the circuit | 0, 0 |
        | the store ends inside the target band | ``s_actual``, ``r_actual``, unchanged |
        | the circuit ran nothing, or brought nothing | 1, 1: a whole step at full power, which the next pass measures |
        | the landing signal-step is at least the minimal signal | the signal-step at most 1, 1 |
        | otherwise | the minimal signal, the signal-step over it |

        Example: a store that would end at 38 °C with the whole step of a full-power generator and at 26 °C without it,
        with a 32 °C target, gets the signal 1 and the ratio ``(32.025 − 26) / (38 − 26) = 0.502``. A store that ends at
        28.0 °C without a modulating boiler and at 32.0 °C with it at a signal of 0.5 for the whole step, with a
        33.5 °C target, gets ``0.5 (33.525 − 28.0) / (32.0 − 28.0) = 0.690625`` for the whole step; with a minimal
        signal of 0.1 and a landing signal-step of 0.05 it gets the signal 0.1 for half the step.

        Args:
            actual_signal: The control signal the generator reports it ran at, from 0 to 1; 1 for one that runs only
                at full power.
            actual_ratio: The actual ratio the generator reports it ran with, from 0 to 1.
            end_temperature_in_celsius: The store's end temperature as read in this pass, in °C.
            end_temperature_without_circuit_in_celsius: The store's end temperature without this circuit, in °C.
            target_temperature_in_celsius: The store temperature at which the controller ends the charge, in °C.
            minimal_signal: The generator's minimal power over its maximal power, from 0 to 1; 1 for one that runs
                only at full power.

        Returns:
            The control signal and the requested ratio to publish, each from 0 to 1.

        Raises:
            ValueError: If the actual signal, the actual ratio or the minimal signal lies outside [0, 1].
        """
        PartLoadRule.validated_ratio(actual_signal, "The start-of-step part-load rule's actual signal")
        PartLoadRule.validated_ratio(actual_ratio, "The start-of-step part-load rule's actual ratio")
        PartLoadRule.validated_ratio(minimal_signal, "The start-of-step part-load rule's minimal signal")
        if end_temperature_without_circuit_in_celsius >= target_temperature_in_celsius:
            return 0.0, 0.0
        deviation_in_kelvin = end_temperature_in_celsius - target_temperature_in_celsius
        if 0.0 <= deviation_in_kelvin <= PartLoadRule.TARGET_BAND_IN_KELVIN:
            return actual_signal, actual_ratio
        rise_in_kelvin = end_temperature_in_celsius - end_temperature_without_circuit_in_celsius
        signal_step = actual_signal * actual_ratio
        if signal_step <= 0.0 or rise_in_kelvin <= 0.0:
            return 1.0, 1.0
        needed_in_kelvin = (
            PartLoadRule.aim_temperature_in_celsius(target_temperature_in_celsius)
            - end_temperature_without_circuit_in_celsius
        )
        # the end temperature is linear in the signal-step, as it is in the lowering rule's ratio
        return cls.signal_and_ratio(landing_signal_step=signal_step * needed_in_kelvin / rise_in_kelvin, minimal_signal=minimal_signal)

    @staticmethod
    def signal_and_ratio(*, landing_signal_step: float, minimal_signal: float) -> Tuple[float, float]:
        """Return the control signal and the part-load ratio by which a modulating device runs a signal-step.

        A signal-step is the device's mean power over the step divided by its maximal power. At or above its minimal
        signal the device runs the whole step at that signal; below it, it runs at the minimal signal for a part of the
        step. Whether the device raises or lowers its store makes no difference. For example, with a minimal signal of
        0.4 a signal-step of 0.7 is the signal 0.7 for the whole step, and one of 0.1 is the signal 0.4 for a quarter of
        it.

        Args:
            landing_signal_step: The signal-step that ends the store where the controller wants it, at least 0. Above 1,
                more than the device can do, it runs the whole step at full power.
            minimal_signal: The device's minimal power over its maximal power, above 0 and at most 1.

        Returns:
            The control signal and the requested ratio, each from 0 to 1.
        """
        if landing_signal_step >= minimal_signal:
            return min(1.0, landing_signal_step), 1.0
        return minimal_signal, landing_signal_step / minimal_signal

    @classmethod
    def lowering_ratio(
        cls,
        *,
        actual_ratio: float,
        end_temperature_in_celsius: float,
        end_temperature_without_circuit_in_celsius: float,
        floor_temperature_in_celsius: float,
    ) -> float:
        """Return a lowering circuit's requested ratio for the next pass: the largest that keeps the store above the floor.

        The distribution circuit names the room temperature a store below which could not heat as its floor; a heat
        pump that cools a buffer names the buffer temperature at which its controller stops cooling. Both solve the
        line the raising rule solves, with that floor as the aim.

        The cases, the first that applies deciding:

        | case | next requested ratio |
        |---|---|
        | the store ends at or below the floor without the circuit | 0 |
        | the circuit ran nothing, or took nothing | 1 |
        | otherwise | ``r_actual (T_wo − T_floor) / (T_wo − T_end)``, clamped to [0, 1] |

        A circuit whose whole step keeps the store above the floor gets 1; one that would overshoot below it gets the
        share of the step that ends at it.

        Args:
            actual_ratio: The actual ratio the circuit reports it ran with, from 0 to 1.
            end_temperature_in_celsius: The store's end temperature as read in this pass, in °C.
            end_temperature_without_circuit_in_celsius: The store's end temperature without this circuit, in °C.
            floor_temperature_in_celsius: The lowest end temperature the circuit may leave the store at, in °C.

        Returns:
            The requested ratio to publish, from 0 to 1.

        Raises:
            ValueError: If the actual ratio lies outside [0, 1].
        """
        PartLoadRule.validated_ratio(actual_ratio, "The start-of-step part-load rule's actual ratio")
        if end_temperature_without_circuit_in_celsius <= floor_temperature_in_celsius:
            return 0.0
        fall_in_kelvin = end_temperature_without_circuit_in_celsius - end_temperature_in_celsius
        if actual_ratio == 0.0 or fall_in_kelvin <= 0.0:
            return 1.0
        allowed_in_kelvin = end_temperature_without_circuit_in_celsius - floor_temperature_in_celsius
        return min(1.0, max(0.0, actual_ratio * allowed_in_kelvin / fall_in_kelvin))


class StartOfStepPartLoadControl:
    """The part of an L1 controller that sets the fraction of a coarse step its device runs on a start-of-step store.

    The controller decides as before whether its device runs; this part decides how much of the step, by
    :class:`StartOfStepPartLoadRule`. It adds three inputs to the controller (the store's end temperature, its end
    temperature without the device's circuit, and the actual ratio the device reports it ran) and a requested-ratio
    output, plus, for a device that raises the store, a target output. As the requested ratio it publishes in every
    pass:

    * 0 while the device does not run;
    * exactly 1 at and below the part-load threshold while it runs, and 1 when no store is wired to the inputs (a
      device feeding a consumer without a store in between runs whole steps);
    * above the threshold, for a device that raises the store, the ratio of
      :meth:`StartOfStepPartLoadRule.raising_signal_and_ratio` for a device that runs only at full power (signal and
      minimal signal 1), at most the budget the controller allows (:meth:`publish_raising`); for a device that lowers it, the ratio of
      :meth:`StartOfStepPartLoadRule.lowering_ratio`, which has no budget (:meth:`publish_lowering`, :meth:`next_requested_lowering_ratio`);
    * under ``force_convergence``, where the controller calls :meth:`publish_held`: above the threshold with a store
      wired, the actual ratio the device reports it ran; otherwise the requested ratio of the last unforced pass. A
      controller of a device that lowers the store may instead keep setting its ratio by the rule in a forced pass,
      as :class:`hisim.components.heat_distribution_system.HeatDistributionController` does.

    The inputs are optional, since a controller may run its device without a store. The part keeps no state.
    """

    def __init__(
        self,
        controller: Component,
        *,
        end_temperature_input_name: str,
        end_temperature_without_circuit_input_name: str,
        actual_ratio_input_name: str,
        requested_ratio_output_name: str,
        device_description: str,
        target_output_name: Optional[str] = None,
    ) -> None:
        """Add the three inputs, the requested-ratio output and, if named, the target output to ``controller``.

        Args:
            controller: The L1 controller this part belongs to; its simulation parameters decide the threshold.
            end_temperature_input_name: The input that reads the store's end temperature.
            end_temperature_without_circuit_input_name: The input that reads the store's end temperature without
                the device's circuit.
            actual_ratio_input_name: The input that reads the actual ratio the device ran with.
            requested_ratio_output_name: The requested-ratio output.
            device_description: How the output descriptions name the device's run, for example "the boiler's
                space-heating charge".
            target_output_name: The target output of a device that raises the store; None for one that lowers it.
        """
        self.runs_part_load: bool = controller.my_simulation_parameters.runs_part_load()
        self.end_temperature_channel: ComponentInput = controller.add_input(
            controller.component_name, end_temperature_input_name, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS, False
        )
        self.end_temperature_without_circuit_channel: ComponentInput = controller.add_input(
            controller.component_name,
            end_temperature_without_circuit_input_name,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )
        self.actual_ratio_channel: ComponentInput = controller.add_input(
            controller.component_name, actual_ratio_input_name, lt.LoadTypes.ANY, lt.Units.FRACTION, False
        )
        self.requested_ratio_channel: ComponentOutput = controller.add_output(
            controller.component_name,
            requested_ratio_output_name,
            lt.LoadTypes.ANY,
            lt.Units.FRACTION,
            output_description=(
                f"The requested part-load ratio of {device_description}, which the controller commands: the fraction "
                "of the step it is to run. 0 while it does not run, 1 for the whole step (always at and below the "
                "part-load threshold); above the threshold the ratio that keeps the store within its range by the end "
                "of the step."
            ),
        )
        self.target_channel: Optional[ComponentOutput] = None
        if target_output_name is not None:
            self.target_channel = controller.add_output(
                controller.component_name,
                target_output_name,
                lt.LoadTypes.TEMPERATURE,
                lt.Units.CELSIUS,
                output_description=(
                    f"The store temperature {device_description} aims at: above the part-load threshold its requested "
                    "ratio ends the store at it or just above it, except on a step the simulator forces to converge."
                ),
            )

    def store_is_wired(self) -> bool:
        """Return whether a store feeds the end-temperature inputs, so the device can run part of a step."""
        return (
            self.end_temperature_channel.source_output is not None
            and self.end_temperature_without_circuit_channel.source_output is not None
        )

    def runs_fractions(self) -> bool:
        """Return whether this part sets fractions below 1: above the threshold, with a store wired."""
        return self.runs_part_load and self.store_is_wired()

    def publish_raising(
        self,
        stsv: SingleTimeStepValues,
        *,
        device_runs: bool,
        target_temperature_in_celsius: float,
        budget: float = 1.0,
    ) -> float:
        """Publish the requested ratio of a device that raises the store, and its target; return the requested ratio.

        Args:
            stsv: The step's values.
            device_runs: Whether the controller has its device running in this pass.
            target_temperature_in_celsius: The store temperature at which the controller ends the charge, in °C.
            budget: The largest fraction of the step left to this device, from 0 to 1.

        Returns:
            The published requested ratio, from 0 to 1.
        """
        if self.target_channel is not None:
            stsv.set_output_value(self.target_channel, target_temperature_in_celsius)
        requested_ratio = self.next_requested_raising_ratio(
            stsv, device_runs=device_runs, target_temperature_in_celsius=target_temperature_in_celsius, budget=budget
        )
        stsv.set_output_value(self.requested_ratio_channel, requested_ratio)
        return requested_ratio

    def next_requested_raising_ratio(
        self,
        stsv: SingleTimeStepValues,
        *,
        device_runs: bool,
        target_temperature_in_celsius: float,
        budget: float = 1.0,
    ) -> float:
        """Return the requested ratio of a device that raises the store, without publishing it (:meth:`publish_raising`).

        A controller that keeps its decision in a state (:class:`hisim.explicit_state_controller.ExplicitStateController`)
        computes the requested ratio here in its ``decide`` and writes it in its ``publish``. For example, a device that
        does not run gets 0.0, and one that runs whole steps gets 1.0, at most ``budget``.

        Args:
            stsv: The step's values, to read the inputs from.
            device_runs: Whether the controller has its device running in this pass.
            target_temperature_in_celsius: The store temperature at which the controller ends the charge, in °C.
            budget: The largest fraction of the step left to this device, from 0 to 1.

        Returns:
            The requested ratio, from 0 to 1.
        """
        if not device_runs:
            return 0.0
        requested_ratio = 1.0
        if self.runs_fractions():
            # The device this part controls runs only at full power: its signal and its minimal signal are 1, so the
            # rule's signal is 1 whenever it runs and the ratio alone lands the store.
            _, requested_ratio = StartOfStepPartLoadRule.raising_signal_and_ratio(
                actual_signal=1.0,
                actual_ratio=self.actual_ratio(stsv),
                end_temperature_in_celsius=stsv.get_input_value(self.end_temperature_channel),
                end_temperature_without_circuit_in_celsius=stsv.get_input_value(
                    self.end_temperature_without_circuit_channel
                ),
                target_temperature_in_celsius=target_temperature_in_celsius,
                minimal_signal=1.0,
            )
        return min(requested_ratio, PartLoadRule.validated_ratio(budget, "The part-load budget"))

    def publish_lowering(
        self, stsv: SingleTimeStepValues, *, device_runs: bool, floor_temperature_in_celsius: float
    ) -> float:
        """Publish the requested ratio of a device that lowers the store; return the requested ratio.

        Args:
            stsv: The step's values.
            device_runs: Whether the controller has its device running in this pass.
            floor_temperature_in_celsius: The lowest end temperature the device may leave the store at, in °C.

        Returns:
            The published requested ratio, from 0 to 1.
        """
        requested_ratio = self.next_requested_lowering_ratio(
            stsv, device_runs=device_runs, floor_temperature_in_celsius=floor_temperature_in_celsius
        )
        stsv.set_output_value(self.requested_ratio_channel, requested_ratio)
        return requested_ratio

    def next_requested_lowering_ratio(
        self, stsv: SingleTimeStepValues, *, device_runs: bool, floor_temperature_in_celsius: float
    ) -> float:
        """Return the requested ratio of a device that lowers the store, without publishing it.

        A controller that keeps its decision in a state (:class:`hisim.explicit_state_controller.ExplicitStateController`)
        computes the requested ratio here in its ``decide`` and writes it in its ``publish``. The requested ratio is
        0 while the device does not run, 1 for a whole step at and below the part-load threshold or without a store,
        and above the threshold :meth:`StartOfStepPartLoadRule.lowering_ratio` of the store's end temperatures and
        the device's actual ratio. For example, a cooling charge whose whole step would take the buffer below its
        target gets the share of the step that ends exactly at it.

        Args:
            stsv: The step's values, to read the inputs from.
            device_runs: Whether the controller has its device running in this pass.
            floor_temperature_in_celsius: The lowest end temperature the device may leave the store at, in °C.

        Returns:
            The requested ratio, from 0 to 1.
        """
        if not device_runs:
            return 0.0
        if not self.runs_fractions():
            return 1.0
        return StartOfStepPartLoadRule.lowering_ratio(
            actual_ratio=self.actual_ratio(stsv),
            end_temperature_in_celsius=stsv.get_input_value(self.end_temperature_channel),
            end_temperature_without_circuit_in_celsius=stsv.get_input_value(self.end_temperature_without_circuit_channel),
            floor_temperature_in_celsius=floor_temperature_in_celsius,
        )

    def publish_held(self, stsv: SingleTimeStepValues) -> None:
        """Publish the requested-ratio output of a forced pass: above the threshold, the actual ratio.

        Above the threshold with a store wired this writes the actual ratio, the one the device reports it ran with, on
        the requested-ratio port. Why: the device then keeps running what it ran and the iteration stops moving. In a
        forced pass the requested-ratio port therefore carries the actual ratio, not the rule's request (bead
        hisim-hydronics-fxix.30 names this; whether a forced pass should keep its request instead is decided
        separately). At and below the threshold, or without a store, the output keeps the value of the last unforced
        pass, as the controller's other outputs do.

        Args:
            stsv: The step's values.
        """
        if self.runs_fractions():
            stsv.set_output_value(self.requested_ratio_channel, self.actual_ratio(stsv))

    def actual_ratio(self, stsv: SingleTimeStepValues) -> float:
        """Return the actual ratio, the part-load ratio the device reports it ran with, as read in this pass.

        Args:
            stsv: The step's values.

        Returns:
            The actual ratio, from 0 to 1.

        Raises:
            ValueError: If the device reported a ratio outside [0, 1].
        """
        return PartLoadRule.validated_ratio(
            stsv.get_input_value(self.actual_ratio_channel), f"{self.actual_ratio_channel.fullname} (actual ratio)"
        )


class StepRunTimeAndStarts(NamedTuple):
    """How long a part-loaded device ran in one step, in s, and how often it started.

    A ``NamedTuple`` rather than a frozen dataclass because devices compute one in every pass of every step.
    """

    #: Run time of the device in this step, in s, from 0 to the step length.
    run_time_in_seconds: float
    #: Starts counted in this step, dimensionless, at least 0: 0 or 1 where the device runs through the step or the
    #: step is at most the part-load threshold long, and an estimate, often a fraction, where it cycles in a longer one.
    starts_in_step: float


@dataclass(frozen=True)
class PartLoadRunTimeEstimator:
    """Run time and starts of a device in one step, from the share of the step it runs.

    At and below the part-load threshold, and in a longer step the device runs through, a start is an off-to-on
    change: a step in which the device runs counts 1 start if it did not run in the step before, else 0.

    In a longer step that the device runs only in part (share ``tau`` between 0 and 1) it cycles inside the step:

    * with a minimum run or idle time, as a burner has, its shortest possible cycle at that share lasts
      ``max(t_run_min / tau, t_idle_min / (1 - tau))``, and the step counts its length over that cycle. For example,
      30 and 15 minutes at a share of 0.5 give a cycle of 60 minutes, 0.25 starts in 15 minutes;
    * with neither, as a solar pump, the step counts 1 start.

    The device ran in such a step, so a step it runs through afterwards continues the last cycle and counts no start.

    The minimum times enter in seconds, not in whole steps, even where a step is longer than they are and the device
    can no longer hold them from step to step: the estimate stands for the cycles a run at a fine step resolves, and
    there the device keeps them. The heat pump does not use this law. Its controller knows the buffer's hysteresis
    band, estimates the cycles from it and publishes whole starts, because the heat pump books a heat loss per start.

    A device builds one estimator from its constants and calls :meth:`step` in every pass.
    """

    #: How far below 1 a share of the step still counts as the whole step, dimensionless: it absorbs the rounding of a
    #: share that is a sum of two circuits' shares.
    WHOLE_STEP_TOLERANCE: ClassVar[float] = 1e-9

    #: The step length, in s, above 0.
    seconds_per_timestep: float
    #: Whether the step is above the part-load threshold (:meth:`SimulationParameters.runs_part_load`).
    runs_part_load: bool
    #: The shortest time the device runs once started, in s, at least 0.
    minimum_running_time_in_seconds: float
    #: The shortest time the device rests once stopped, in s, at least 0.
    minimum_idle_time_in_seconds: float

    def __post_init__(self) -> None:
        """Refuse a step length that is not finite and above 0 s, and a minimum time that is not finite and at least 0 s.

        Raises:
            ValueError: If one of the three times is out of its range.
        """
        if not 0.0 < self.seconds_per_timestep < math.inf:
            raise ValueError(f"seconds_per_timestep must be a finite number above 0 s, got {self.seconds_per_timestep!r}.")
        for name in ("minimum_running_time_in_seconds", "minimum_idle_time_in_seconds"):
            seconds = getattr(self, name)
            if not 0.0 <= seconds < math.inf:
                raise ValueError(f"{name} must be a finite number of at least 0 s, got {seconds!r}.")

    def cycling_starts_per_step(self, run_time_fraction: float) -> float:
        """Return the estimated starts in a step above the threshold that the device runs only in part.

        Args:
            run_time_fraction: The share of the step the device runs, above 0 and below 1.

        Returns:
            The starts, dimensionless, above 0: the step length over the shortest cycle, or 1 without minimum times.
        """
        shortest_cycle_in_seconds = max(
            self.minimum_running_time_in_seconds / run_time_fraction,
            self.minimum_idle_time_in_seconds / (1.0 - run_time_fraction),
        )
        return self.seconds_per_timestep / shortest_cycle_in_seconds if shortest_cycle_in_seconds > 0.0 else 1.0

    def step(self, *, run_time_fraction: float, was_running: bool) -> StepRunTimeAndStarts:
        """Return the run time and the starts of one step.

        Args:
            run_time_fraction: The share of the step the device runs, from 0 to 1.
            was_running: Whether the device ran in the previous step.

        Returns:
            The run time, in s, and the starts.

        Raises:
            ValueError: If ``run_time_fraction`` is outside [0, 1] or NaN.
        """
        run_time_fraction = PartLoadRule.validated_ratio(run_time_fraction, "run_time_fraction")
        if run_time_fraction <= 0.0:
            return StepRunTimeAndStarts(run_time_in_seconds=0.0, starts_in_step=0.0)
        if self.runs_part_load and run_time_fraction < 1.0 - self.WHOLE_STEP_TOLERANCE:
            starts_in_step = self.cycling_starts_per_step(run_time_fraction)
        else:
            starts_in_step = 0.0 if was_running else 1.0
        return StepRunTimeAndStarts(
            run_time_in_seconds=run_time_fraction * self.seconds_per_timestep, starts_in_step=starts_in_step
        )


class OperatingTimeAndStartsOutputs:
    """The operating time and the starts a part-loaded device publishes per step, and the two KPIs summed from them.

    Both outputs declare :attr:`hisim.loadtypes.OutputAggregation.SUM`, so daily, monthly and whole-run summaries add
    them up. The starts of a step may be a fraction (:class:`PartLoadRunTimeEstimator`); only the KPI rounds their sum
    to a whole number.
    """

    def __init__(
        self,
        device: Component,
        *,
        operating_time_output_name: str,
        starts_output_name: str,
        device_description: str,
    ) -> None:
        """Register the two outputs on ``device``.

        Args:
            device: The device that runs.
            operating_time_output_name: The field name of the operating-time output.
            starts_output_name: The field name of the starts output.
            device_description: What runs, as the output descriptions name it, for example "the solar pump".
        """
        self.operating_time_channel: ComponentOutput = device.add_output(
            object_name=device.component_name,
            field_name=operating_time_output_name,
            load_type=lt.LoadTypes.TIME,
            unit=lt.Units.SECONDS,
            output_description=(
                f"Operating time of {device_description} in this step, in s: the share of the step it runs times the "
                "step length."
            ),
            aggregation=lt.OutputAggregation.SUM,
        )
        self.starts_channel: ComponentOutput = device.add_output(
            object_name=device.component_name,
            field_name=starts_output_name,
            load_type=lt.LoadTypes.ANY,
            unit=lt.Units.ANY,
            output_description=(
                f"Number of starts of {device_description} in this step, dimensionless: off-to-on changes at and below "
                "the part-load threshold, and an estimate of the cycles, which may be a fraction, in a longer step it "
                "runs only in part."
            ),
            aggregation=lt.OutputAggregation.SUM,
        )

    def publish(self, stsv: SingleTimeStepValues, step_result: StepRunTimeAndStarts) -> None:
        """Write this step's operating time (in s) and starts to the device's outputs."""
        stsv.set_output_value(self.operating_time_channel, step_result.run_time_in_seconds)
        stsv.set_output_value(self.starts_channel, step_result.starts_in_step)

    @staticmethod
    def total_of(channel: ComponentOutput, all_outputs: Sequence[ComponentOutput], results: pd.DataFrame) -> float:
        """Return the sum of one output over the run, in the output's unit.

        Args:
            channel: The output to add up.
            all_outputs: Every output of the run, in the order of the columns of ``results``.
            results: The run's result table, one column per output.

        Returns:
            The sum over all steps.

        Raises:
            ValueError: If the output is not among ``all_outputs``.
        """
        for position, output in enumerate(all_outputs):
            if output is channel:
                return float(results.iloc[:, position].sum())
        raise ValueError(f"The output {channel.full_name} is not among the outputs of this run, so it has no total.")

    def kpi_entries(
        self, all_outputs: Sequence[ComponentOutput], results: pd.DataFrame, *, tag: KpiTagEnumClass
    ) -> List[KpiEntry]:
        """Return the KPIs "Operating hours", in h, and "Number of starts" of the device over the run.

        Args:
            all_outputs: Every output of the run, in the order of the columns of ``results``.
            results: The run's result table, one column per output.
            tag: The KPI group of the device.

        Returns:
            The two entries.
        """
        operating_time_in_hours = self.total_of(self.operating_time_channel, all_outputs, results) / 3600.0
        number_of_starts = self.total_of(self.starts_channel, all_outputs, results)
        description = self.operating_time_channel.component_name
        return [
            KpiEntry(name="Operating hours", unit="h", value=round(operating_time_in_hours, 1), tag=tag, description=description),
            KpiEntry(name="Number of starts", unit="-", value=round(number_of_starts), tag=tag, description=description),
        ]
