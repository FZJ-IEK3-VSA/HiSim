"""Defines the component class and helpers.

The component class is the base class for all other components.

The configuration base classes this module used to define — ``ComponentID``,
``ConfigBase`` and ``DisplayConfig`` — now live one layer below, in the
:mod:`hisim.config` package, and are used here through the ``cfg`` module alias. No
compatibility alias is left behind on purpose: ``hisim.component`` is the component
*runtime*, and code that needs a configuration base class imports it from
``hisim.config`` directly, which makes the layering visible at every call site.
"""

from __future__ import annotations

import dataclasses as dc
import json
import os
import typing
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, Type, Union

import pandas as pd

from hisim import config as cfg, loadtypes as lt, log
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance
from hisim.contracts.energy_ports import (
    ComponentKind,
    EnergyPort,
    FluidLoop,
    FluidLoopChannel,
    FluidLoopEnd,
    FluidLoopError,
    FluidLoopPortSetRecord,
    LoopChannelRef,
    LoopQuantity,
    MeteredExchange,
    StatisticTag,
)
from hisim.contracts.energy_ratio import EnergyRatio, EnergyRatioName
from hisim.contracts.kpi_structure import KpiEntry, KpiSource
from hisim.contracts.run_record import ComponentInputRecord, ComponentOutputRecord, ComponentRunRecord
from hisim.preparation.store import PreparedSeriesStore
from hisim.simulationparameters import SimulationParameters

# Package


@dataclass
class ComponentConnection:
    """Used in the component class for defining a connection."""

    target_input_name: str
    source_class_name: str
    source_output_name: str
    source_instance_name: Optional[str] = None


class ComponentOutput:
    """Used in the component class for defining an output."""

    def __init__(
        self,
        object_name: str,
        field_name: str,
        load_type: lt.LoadTypes,
        unit: lt.Units,
        postprocessing_flag: Optional[List[Any]] = None,
        energy_port: Optional[EnergyPort] = None,
        output_description: Optional[str] = None,
        source_component_class: Optional[str] = None,
        *,
        component_id: cfg.ComponentID,
        display_config: Optional[cfg.DisplayConfig] = None,
        may_be_non_finite: bool = False,
        aggregation: Optional[lt.OutputAggregation] = None,
        fluid_loop: Optional[FluidLoopChannel] = None,
        statistic: Optional[StatisticTag] = None,
    ):
        """Defines a component output.

        Besides the display and load-type metadata, an output carries the structured identity
        of the component that produced it. Postprocessing needs to know which building object
        an output belongs to, and it must not obtain that by taking the runtime name apart, so
        the owning :py:class:`~hisim.config.ComponentID` is stored alongside the derived ``component_name``.
        The identity is deliberately REQUIRED (keyword-only): an output without an owner would
        silently fall into the default building group and corrupt per-building KPIs, so a
        missing identity must fail at construction rather than at aggregation.

        The field name is held to the same identifier rule as the component name, and for the
        same reason: a declarative energy-system file addresses a producing port as the dotted
        half of ``from: <component>.<port>``, and that grammar accepts an identifier and nothing
        else. Checking it here means a port nobody could reference fails the moment the class declaring
        it is built.

        An output that carries energy states its role and carrier in the component's energy
        balance with ``energy_port`` (:mod:`hisim.contracts.energy_ports`); the balance check and the
        Sankeys read nothing else. An output that is a leg of a fluid loop, the flow or the
        temperature of the fluid leaving the component, says so with ``fluid_loop``
        (:class:`~hisim.contracts.energy_ports.FluidLoopChannel`); a channel takes one of the two or neither.

        ``display_config`` is the owning component's display configuration, set by
        :meth:`Component.add_output` and the dynamic components' output builders. With
        ``component_id`` it is what lets a component that reports a KPI on behalf of the
        component feeding one of its inputs (the energy management system) name that component's
        :class:`~hisim.contracts.kpi_structure.KpiSource` exactly as the
        component names it itself. ``None`` only on an output built by hand, outside a component.

        ``may_be_non_finite`` declares that the output may hold NaN or infinite values, for example a quantity that
        is undefined while a device stands still. Every other output must be finite in every step: after the run,
        the setup rule ``AR-01`` (:class:`~hisim.setup_rules.results.Finite`) fails a run whose result table holds a NaN
        or an infinity in a column that does not declare it.

        ``aggregation`` says how post-processing combines the output's time steps into monthly
        values and a run total (:class:`~hisim.loadtypes.OutputAggregation`). Left out, it follows
        the unit: a power in W is averaged, an energy in Wh summed. A component declares it where
        that is wrong, e.g. ``LAST`` for a running total in Wh, whose monthly sum means nothing.

        ``statistic`` names what the output represents for the statistics of the balance report, for example a
        battery's state of charge (:class:`~hisim.contracts.energy_ports.StatisticTag`).

        Raises:
            ValueError: If ``field_name`` or ``object_name`` is not a well-formed identifier.
                The prefix is normally the already-validated component name, but a direct
                construction can pass anything, and an unusable prefix would defeat the rule
                on the very column name it exists for. Also if ``energy_port`` is given for an
                output that is neither a power nor an energy nor a fuel's mass flow
                (:meth:`hisim.contracts.energy_ports.EnergyPort.validate_unit`), or if the unit does not fit ``statistic``
                (:meth:`hisim.contracts.energy_ports.StatisticTag.check_fits`).
            FluidLoopError: If ``fluid_loop`` does not fit the output: a quantity of an input, a
                unit other than its quantity's, or an ``energy_port`` beside it.
        """
        cfg.NameSyntax.require_component_key(object_name)
        cfg.NameSyntax.require_identifier(field_name, "component output")
        if energy_port is not None:
            EnergyPort.validate_unit(unit, energy_port.carrier)
        if fluid_loop is not None:
            fluid_loop.check_fits(object_name, field_name, unit, is_input=False, energy_port=energy_port)
        if statistic is not None:
            statistic.check_fits(object_name, field_name, unit)
        self.full_name: str = object_name + " # " + field_name
        self.component_name: str = object_name
        self.field_name: str = field_name
        self.display_name: str = field_name
        self.load_type: lt.LoadTypes = load_type
        self.unit: lt.Units = unit
        self.global_index: int = -1
        #: Whether an input of the run reads this output; the wiring sets it before the first step. A component may skip
        #: the calculation of an output nobody reads.
        self.is_read: bool = False
        self.postprocessing_flag: Optional[List[Any]] = postprocessing_flag
        self.energy_port: Optional[EnergyPort] = energy_port
        #: The fluid loop this output is a leg of, and which quantity, or None.
        self.fluid_loop: Optional[FluidLoopChannel] = fluid_loop
        #: The balance-report statistic role and rating/capacity metadata of this output, or None.
        self.statistic: Optional[StatisticTag] = statistic
        self.output_description: Optional[str] = output_description
        self.source_component_class: Optional[str] = source_component_class
        self.component_id: cfg.ComponentID = component_id
        self.display_config: Optional[cfg.DisplayConfig] = display_config
        self.may_be_non_finite: bool = may_be_non_finite
        self.aggregation: lt.OutputAggregation = (
            aggregation if aggregation is not None else lt.OutputAggregation.of_unit(unit)
        )

    @property
    def building_label(self) -> str:
        """Returns the building object this output is grouped under in postprocessing.

        Delegates to the owning component's identity: the component's building when one is
        set, and the default single-building label otherwise. Identity is mandatory on every
        output, so there is no fallback path for ownerless outputs.
        """
        return self.component_id.building_label

    def get_pretty_name(self) -> str:
        """Gets a pretty name for a component output."""
        return ComponentOutputRecord.column_header(self.component_name, self.display_name, self.load_type, self.unit)

    def to_record(self) -> ComponentOutputRecord:
        """Return a frozen plain-data snapshot of this output for post-processing."""
        return ComponentOutputRecord(
            component_name=self.component_name,
            field_name=self.field_name,
            full_name=self.full_name,
            display_name=self.display_name,
            load_type=self.load_type,
            unit=self.unit,
            component_id=self.component_id,
            aggregation=self.aggregation,
            output_description=self.output_description,
            postprocessing_flag=tuple(self.postprocessing_flag) if self.postprocessing_flag is not None else None,
            energy_port=self.energy_port,
            fluid_loop=self.fluid_loop,
            statistic=self.statistic,
            may_be_non_finite=self.may_be_non_finite,
        )


class ComponentInput:
    """Used in the component class for defining an input."""

    def __init__(
        self,
        object_name: str,
        field_name: str,
        load_type: lt.LoadTypes,
        unit: lt.Units,
        mandatory: bool,
        allow_unconnected_mandatory: bool = False,
        *,
        fluid_loop: Optional[FluidLoopChannel] = None,
        energy_port: Optional[EnergyPort] = None,
    ):
        """Initializes a component input.

        Args:
            object_name: Name of the component that owns this input.
            field_name: Name of the input field.
            load_type: Physical load type of the input.
            unit: Unit of the input.
            mandatory: Whether this input must be connected to a source output.
            allow_unconnected_mandatory: When True and the input is
                mandatory, :meth:`ComponentWrapper.connect_inputs` logs a
                warning instead of raising if no matching output is found. Use
                this for mandatory inputs whose source output may legitimately
                not exist (e.g. a heat pump's DHW electrical power output when
                domestic hot water preparation is disabled).
            fluid_loop: The fluid loop this input is a leg of, the flow or the temperature of the
                fluid arriving, and which quantity (:class:`~hisim.contracts.energy_ports.FluidLoopChannel`);
                None for an input that is no leg of a loop.
            energy_port: What the energy arriving on this input is in the component's balance
                (:mod:`hisim.contracts.energy_ports`): the balance books the column of the output connected to
                it, with that output's component as the peer. None for an input that books nothing.

        Raises:
            FluidLoopError: If ``fluid_loop`` does not fit the input: a quantity of an output, a
                unit other than its quantity's, or an ``energy_port`` beside it.
            ValueError: If ``field_name`` or ``object_name`` is not a well-formed identifier.
                An input is written as its own key in a declarative energy-system file rather
                than behind a dot, so the grammar does not force the rule on it the way it does
                on an output; it is enforced anyway, because an input and an output of the same
                flow that spelled their names by different rules would be a trap for every
                reader of both. Also if ``energy_port`` is given for an input that is neither a
                power nor an energy nor a fuel's mass flow, or does not fit an input
                (:meth:`hisim.contracts.energy_ports.EnergyPort.check_fits_an_input`).
        """
        cfg.NameSyntax.require_component_key(object_name)
        cfg.NameSyntax.require_identifier(field_name, "component input")
        if energy_port is not None:
            EnergyPort.validate_unit(unit, energy_port.carrier)
            energy_port.check_fits_an_input(object_name, field_name, unit)
        if fluid_loop is not None:
            fluid_loop.check_fits(object_name, field_name, unit, is_input=True, energy_port=energy_port)
        self.fullname: str = object_name + " # " + field_name
        self.component_name: str = object_name
        self.field_name: str = field_name
        self.loadtype: lt.LoadTypes = load_type
        self.unit: lt.Units = unit
        self.global_index: int = -1
        self.src_object_name: Optional[str] = None
        self.src_field_name: Optional[str] = None
        self.source_output: Optional[ComponentOutput] = None
        self.is_mandatory = mandatory
        self.allow_unconnected_mandatory: bool = allow_unconnected_mandatory
        #: The fluid loop this input is a leg of, and which quantity, or None.
        self.fluid_loop: Optional[FluidLoopChannel] = fluid_loop
        #: What the energy arriving on this input is in the component's balance, or None.
        self.energy_port: Optional[EnergyPort] = energy_port

    def to_record(
        self, output_records: Optional[Mapping[int, ComponentOutputRecord]] = None
    ) -> ComponentInputRecord:
        """Return a frozen plain-data snapshot of this input and its resolved source wiring.

        Args:
            output_records: The records made already, by the ``id`` of their live output, so that the input shares its
                source's record; a source that is not in it gets a record of its own.

        Returns:
            The record; its ``source_output`` is None when nothing is connected.
        """
        source_record: Optional[ComponentOutputRecord] = None
        if self.source_output is not None:
            if output_records is not None and id(self.source_output) in output_records:
                source_record = output_records[id(self.source_output)]
            else:
                source_record = self.source_output.to_record()
        return ComponentInputRecord(
            component_name=self.component_name,
            field_name=self.field_name,
            load_type=self.loadtype,
            unit=self.unit,
            src_object_name=self.src_object_name,
            src_field_name=self.src_field_name,
            source_output=source_record,
            energy_port=self.energy_port,
            fluid_loop=self.fluid_loop,
        )


@dataclass(frozen=True)
class FluidLoopPortSet(FluidLoopEnd):
    """One component's channels of one fluid loop, keyed by the quantity each carries.

    The build groups a component's tagged channels by the :class:`~hisim.contracts.energy_ports.FluidLoop` their tags name
    (:meth:`group`); one group is a port set, with one channel of each of the fluid's four quantities (D1 of
    ``roadmap/fluid_loops_spec.md``) and, where the member tags it, the output with the heat it books. For example, a
    buffer's ``generator`` set holds its inputs ``WaterMassFlowRateFromHeatGenerator`` (``FLOW_IN``) and
    ``WaterTemperatureFromHeatGenerator`` (``TEMPERATURE_IN``) and its outputs ``WaterMassFlowRateToHeatGenerator``
    (``FLOW_OUT``) and ``WaterTemperatureToHeatGenerator`` (``TEMPERATURE_OUT``).

    Attributes:
        component_name: The component the channels belong to.
        loop: The loop, as the component states it.
        channels: The channel of each quantity the component tags on the loop.
    """

    channels: Mapping[LoopQuantity, Union[ComponentInput, ComponentOutput]]

    def to_record(self) -> FluidLoopPortSetRecord:
        """Return a frozen plain-data snapshot of this fluid-loop port set."""
        return FluidLoopPortSetRecord(
            component_name=self.component_name,
            loop=self.loop,
            channels={quantity: LoopChannelRef(channel.field_name) for quantity, channel in self.channels.items()},
        )

    @staticmethod
    def tagged_channels(
        channels: Sequence[Union[ComponentInput, ComponentOutput]],
    ) -> Dict[FluidLoop, Dict[LoopQuantity, Union[ComponentInput, ComponentOutput]]]:
        """Return a component's tagged channels by the fluid loop their tags name, each keyed by its quantity.

        The loops come in the order they first appear in ``channels``; untagged channels are skipped, and a channel
        without a ``fluid_loop`` attribute counts as untagged. For example, a boiler's four space-heating channels and
        its four hot-water channels give two loops of four channels each; a tank that tags only its flow in gives one
        loop with one channel.

        Args:
            channels: The component's inputs and outputs.

        Returns:
            The channels of each loop by quantity.
        """
        grouped: Dict[FluidLoop, Dict[LoopQuantity, Union[ComponentInput, ComponentOutput]]] = {}
        for channel in channels:
            tag: Optional[FluidLoopChannel] = getattr(channel, "fluid_loop", None)
            if tag is not None:
                grouped.setdefault(tag.loop, {})[tag.quantity] = channel
        return grouped

    @staticmethod
    def half_tagged(component_name: str, channels: Sequence[Union[ComponentInput, ComponentOutput]]) -> List[str]:
        """Return one sentence for every loop a component tags by half, without all four of the fluid's quantities; empty when there is none.

        Rule 0 of §3.3 of ``roadmap/fluid_loops_spec.md``: a member of a loop has a flow in, a flow out, a temperature
        in and a temperature out. For example, a tank that tags its flow in and both temperatures of its loop
        ``generator`` gives ``Tank tags the loop 'generator' by half: it tags FlowIn (flow_in), TemperatureIn
        (temperature_in), TemperatureOut (temperature_out) and lacks flow_out; ...``. The build refuses such a loop
        with the setup rule ``FL-01`` (``hisim/setup_rules/fluid_loops.py``), and :meth:`group` refuses it again for a
        caller outside a build.

        Args:
            component_name: The component the channels belong to.
            channels: Its inputs and outputs (:meth:`tagged_channels`).

        Returns:
            The sentences, one per loop tagged by half, in the order the loops first appear.
        """
        sentences: List[str] = []
        for loop, by_quantity in FluidLoopPortSet.tagged_channels(channels).items():
            missing = [quantity.value for quantity in FluidLoopPortSet.missing_quantities(by_quantity)]
            if missing:
                tagged = ", ".join(f"{channel.field_name} ({quantity.value})" for quantity, channel in by_quantity.items())
                sentences.append(
                    f"{component_name} tags the loop {loop.name!r} by half: it tags {tagged} and lacks "
                    f"{', '.join(missing)}; a member of a fluid loop has a flow in, a flow out, a temperature in and "
                    "a temperature out."
                )
        return sentences

    @staticmethod
    def group(
        component_name: str, channels: Sequence[Union[ComponentInput, ComponentOutput]]
    ) -> Tuple["FluidLoopPortSet", ...]:
        """Group a component's channels by the fluid loop their tags name, one port set per loop.

        The sets come in the order their loops first appear in ``channels`` (:meth:`tagged_channels`). Untagged
        channels are skipped. For example, a boiler's four space-heating channels and its four hot-water channels give
        two sets. A loop tagged by half cannot be a port set: the build refuses it first, with the setup rule
        ``FL-01``, and a caller outside a build gets the same sentence here (:meth:`half_tagged`).

        Args:
            component_name: The component the channels belong to.
            channels: Its inputs and outputs; a channel without a ``fluid_loop`` attribute counts as untagged.

        Returns:
            The port sets.

        Raises:
            FluidLoopError: For a loop tagged by half, naming the component, the loop, the channels it tags and the
                quantities it lacks.
        """
        half_tagged = FluidLoopPortSet.half_tagged(component_name, channels)
        if half_tagged:
            raise FluidLoopError(half_tagged[0])
        return tuple(
            FluidLoopPortSet(component_name, loop, by_quantity)
            for loop, by_quantity in FluidLoopPortSet.tagged_channels(channels).items()
        )


class SingleTimeStepValues:
    """The values of one time step: one Python float per output of the run, read and written through the ports.

    Every value is a float. ``set_output_value`` stores ``float(value)``, so an int, a bool or a numpy scalar a
    component publishes arrives as the same number in float form, and an unconnected input reads 0.0. For example,
    a controller that publishes its mode as the int 1 is read back as 1.0, and its result column is a float column.

    Why: a result column holds one type for the whole run, whatever a component publishes in a given step, and a
    loop that holds the step values as one vector of 64-bit floats (the planned Rust engine) hands every component
    the same values as this one. Converting costs about 1 % of a run's time.
    """

    #: How far a value may move in a pass for the time step to count as converged (``is_close_enough_to_previous``).
    CONVERGENCE_THRESHOLD: ClassVar[float] = 0.0001

    def __init__(self, number_of_values: int):
        """Initializes a new single time step values class."""
        self.values = [0.0] * number_of_values

    def copy_values_from_other(self, other):
        """Copy all values from a single time step values."""
        self.values = other.values[:]

    def clone(self):
        """Makes a copy of the current object."""
        newstsv = SingleTimeStepValues(len(self.values))
        newstsv.values = self.values[:]
        return newstsv

    def get_input_value(self, component_input: ComponentInput) -> float:
        """Return the value an input reads in this pass: its source output's value, or 0.0 when it is unconnected."""
        if component_input.source_output is None:
            return 0.0
        return self.values[component_input.source_output.global_index]

    def get_output_value(self, output: ComponentOutput) -> float:
        """Return what one of the component's own outputs holds: the previous pass's value until it is set in this pass.

        In the first pass of a step that is the value the step before ended with. A component reads only its own outputs
        here; another component's value reaches it through an input. The read does not count for
        :attr:`ComponentOutput.is_read`, so an output read here has to be set in every pass.
        """
        return self.values[output.global_index]

    def set_output_value(self, output: ComponentOutput, value: float) -> None:
        """Set an output's value in this pass, as a float (``float(value)``; the class docstring says why)."""
        self.values[output.global_index] = float(value)

    def is_close_enough_to_previous(self, previous_values: "SingleTimeStepValues") -> bool:
        """Checks if the values are sufficiently similar to another array."""
        count = len(self.values)
        for i in range(count):
            if abs(previous_values.values[i] - self.values[i]) > self.CONVERGENCE_THRESHOLD:
                return False
        return True

    def get_differences_for_error_msg(self, previous_values: Any, outputs: List[ComponentOutput]) -> str:
        """Gets a pretty error message for the differences between two time steps."""
        count = len(self.values)
        error_msg = ""
        for i in range(count):
            if abs(previous_values.values[i] - self.values[i]) > self.CONVERGENCE_THRESHOLD:
                error_msg += (
                    outputs[i].get_pretty_name()
                    + " previously: "
                    + f"{previous_values.values[i]:4.2f}"
                    + " currently: "
                    + f"{self.values[i]:4.2f}"
                    + " | "
                )
        return error_msg


class ComponentNameMismatchError(ValueError):
    """A component was constructed, or declared a channel, under a name other than its config's ``component_id.key``."""


class Component:
    """Base class for all components.

    A concrete component does not derive from this class alone: it inherits one of the five kind base classes
    below (:class:`DataSourceComponent`, :class:`L2ControllerComponent`, :class:`L1ControllerComponent`,
    :class:`PhysicsComponent`, :class:`MeterComponent`), which states its role and so its place in a pass
    (:class:`ComponentKinds`). For example, ``class Battery(PhysicsComponent)``. The simulator refuses a component
    whose class has no kind when it is added.
    """

    # Cost role declaration for the lifecycle cost engine (roadmap/cost_spec.md §9.2). PRICED
    # components must return facts from `get_cost_facts()` or have an adapter table entry,
    # FREE_OF_COST components must return None, METER components must declare
    # `metered_exchanges()`, from which they are billed. Every subclass must override this in its own class body:
    # UNDECLARED is only the loadable default. A component that still carries it, or does not do what its
    # role demands, aborts any lifecycle-cost run it appears in — at simulation start via
    # the setup rules CB-08, CB-09 and CB-15 (hisim/setup_rules/components.py), and again in the postprocessing bridge under D7.
    cost_relevance: ClassVar[CostRelevance] = CostRelevance.UNDECLARED

    #: Why this component declares no energy port although it is neither a controller nor a meter, or None.
    #: Controllers are exempt from the energy balance by their kind: a controller decides, it moves no energy (owner
    #: decision D1 of the complete Sankey spec); a meter is a node by what it meters (:meth:`metered_exchanges`). Any
    #: other component that moves no energy states the reason on its own class, for example a helper that sums two
    #: inputs; the balance then lists it as exempt instead of undeclared and never draws it as the peer of a port
    #: (:class:`hisim.postprocessing.energy_balance.ports.Exemptions`).
    ENERGY_PORTS_EXEMPT_BECAUSE: ClassVar[Optional[str]] = None

    #: The kind of the component as a plain value, which each kind base class sets; a class without a kind has none.
    COMPONENT_KIND: ClassVar[ComponentKind]

    #: Per fluid-loop name, the output field names that report a storage's counterfactual end temperature without that
    #: loop; empty on components without such outputs. Setup rule ``FL-09`` refuses a reader wired to an idle loop's output.
    WITHOUT_CIRCUIT_OUTPUTS_BY_LOOP: ClassVar[Mapping[str, Tuple[str, ...]]] = MappingProxyType({})

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """What this component publishes as the exchange of a carrier at the system boundary; empty for most.

        A meter declares it, for example the electricity meter its grid import and export. The energy balance then
        draws the meter as a node between the carrier's boundary node and the devices whose metered ports it reads,
        and checks per step that what it publishes equals what it reads (owner decision Q-J of the complete Sankey
        spec, :class:`hisim.contracts.energy_ports.MeteredExchange`). It is a method, not a class attribute, because a meter's
        carrier may be its configuration's: a gas meter counts natural gas in one house and hydrogen in the next.

        The lifecycle cost engine bills what is declared here and nothing else: the import at the carrier's price, the
        export at the feed-in terms of its contract, which by default only electricity has. A device's own consumption
        is not priced, so no energy is billed twice. No energy manager of HiSim declares an exchange; its house needs an
        electricity meter to be billed.

        Returns:
            One exchange per carrier the component meters; the default, for a component that meters nothing, is empty.
        """
        return ()

    def energy_ratios(self, column: Callable[[str], pd.Series]) -> Dict[EnergyRatioName, EnergyRatio]:  # pylint: disable=unused-argument
        """Say from which powers the efficiencies of this component over a month are formed; none for most components.

        A component that publishes a COP or an efficiency declares that output ``OutputAggregation.RATIO``, because a mean
        of it counts the idle steps as 0, and returns here what it delivers and what it takes. The monthly result table gets
        one column for each ratio. For example, an air conditioner returns its heat over its electricity while it heats and
        while it cools. It is called once, after the run.

        Args:
            column: Returns the results of one of this component's outputs, indexed by time, by the output's field name.

        Returns:
            The powers by the name of the ratio.
        """
        return {}

    @classmethod
    def get_classname(cls):
        """Gets the class name. Helper function for default connections."""
        return cls.__name__

    @classmethod
    def get_full_classname(cls) -> str:
        """Gets the class name. Helper function for default connections."""
        return cls.__module__ + "." + cls.__name__

    def __init__(
        self,
        name: str,
        my_simulation_parameters: SimulationParameters,
        my_config: cfg.ConfigBase,
        my_display_config: cfg.DisplayConfig,
    ) -> None:
        """Initializes the component class.

        Args:
            name: The unique runtime name of this component; it must equal
                ``my_config.component_id.key``. It becomes the prefix of every output name and
                therefore of every result column, and it is the key a declarative
                energy-system file addresses this component by, so it has to be a plain
                identifier.
            my_simulation_parameters: The simulation-wide parameters (time range, resolution,
                post-processing options) the component reads and is stepped with.
            my_config: The component's own configuration; it must be a
                :class:`~hisim.config.ConfigBase` and must no longer carry any unresolved
                ``AUTO`` field.
            my_display_config: The name under which the results show this component.

        Raises:
            ValueError: If ``name`` is not a usable identifier, if ``my_simulation_parameters``
                is ``None``, or if ``my_config`` is not a ``ConfigBase``.
            ComponentNameMismatchError: If ``name`` is not ``my_config.component_id.key``.
            ConfigSizingError: If ``my_config`` still has fields awaiting sizing.
        """
        # The single choke point where a component's runtime name becomes real. Enforcing the
        # identifier rule here catches a name typed in a setup and a name that arrived from a
        # config class's own default alike, which a check on the declarative file's keys would
        # never see: a defaulted identity is one nobody has to write down. An assembly member's
        # name is its serialized address, identifiers joined by '-' (assemblies_spec.md §2.4).
        cfg.NameSyntax.require_component_key(name)
        self.component_name: str = name
        self.inputs: List[ComponentInput] = []
        self.outputs: List[ComponentOutput] = []
        self.my_simulation_parameters: SimulationParameters = my_simulation_parameters
        if my_simulation_parameters is None:
            raise ValueError("My Simulation parameters was None.")
        #: The calculation's prepared series, which the simulator hands over when it adds the component
        #: (:meth:`set_prepared_series`); a component reads its own results there in ``i_prepare_simulation``.
        self.prepared_series: PreparedSeriesStore
        self.default_connections: Dict[str, List[ComponentConnection]] = {}
        if isinstance(my_config, cfg.ConfigBase):
            # The central sizing check: a config that still
            # carries the AUTO sentinel anywhere must never reach a running component, no
            # matter whether it came from a preset, a scenario file or manual construction.
            # The error prints each unresolved field with its declared law, so the fix
            # (call .resolve(ctx) or assign a concrete value) is obvious from the message.
            unresolved = cfg.auto_fields(my_config)
            if unresolved:
                raise cfg.ConfigSizingError(
                    f"The config of component '{my_config.component_id.key}' "
                    f"({type(my_config).__name__}) still requires sizing in "
                    f"{len(unresolved)} field(s):\n{cfg.describe_auto_fields(my_config)}\n"
                    "Call .resolve(ctx) with a SizingContext or set the fields explicitly."
                )
            # The runtime name and the structured identity are one string: the name prefixes
            # every output and result column, the identity's key is what a KPI source, an
            # energy-system file and the economics address the component by. A name that
            # differs would make the same component two different things in two places.
            if name != my_config.component_id.key:
                raise ComponentNameMismatchError(
                    f"Component {type(self).__name__} ({type(my_config).__name__}) was constructed with the "
                    f"name '{name}', but its config's component_id.key is '{my_config.component_id.key}'; a "
                    "component's name must be its key (pass name=my_config.component_id.key)."
                )
            # Subclasses read their concrete config's fields off this base-typed slot; that
            # works for the type checker because ConfigBase carries a checking-only
            # __getattr__/__setattr__ escape hatch (see there).
            self.config: cfg.ConfigBase = my_config
        else:
            raise ValueError(
                "The argument my_config is not a ConfigBase object.",
                "Please check your components' configuration classes and inherit from ConfigBase class according to hisim/components/example_component.py.",
            )
        self.my_display_config: cfg.DisplayConfig = my_display_config
        self.log_connections: List[Any] = []
        self.enable_logging = my_simulation_parameters.log_connections

    @property
    def component_id(self) -> cfg.ComponentID:
        """Returns the structured identity of this component.

        This is a convenience shortcut for ``self.config.component_id`` so that component code
        and postprocessing can reach the building, the unit and the plain name of a component
        without going through the configuration object every time. The identity is owned by
        the configuration, which stays the single source of truth.
        """
        return self.config.component_id

    def get_component_name(self) -> str:
        """Creates the unique runtime name of this component.

        The name is derived purely from the structured identity on the configuration, i.e. it
        is :py:attr:`~hisim.config.ComponentID.key`. Unlike the previous implementation this no longer
        consults the ``multiple_buildings`` simulation parameter: whether a building appears in
        the name is decided by whether the configuration carries a building at all, which makes
        the runtime name a property of the component itself rather than of a global flag.
        """
        return self.config.component_id.key

    def add_default_connections(self, connections: List[ComponentConnection]) -> None:
        """Adds a default connection list definition."""

        if not connections:
            raise ValueError(
                f"connections list is empty for component {self.component_name}. "
                "Cannot add default connections from an empty list."
            )
        component_name = connections[0].source_class_name
        for connection in connections:
            if connection.source_class_name != component_name:
                raise ValueError("Trying to add connections to different components in one go.")
        self.default_connections[component_name] = connections
        log.trace(
            "added default connections for connections from : " + component_name + "\n" + str(self.default_connections)
        )

    def i_prepare_simulation(self) -> None:
        """Gets called before the simulation to prepare the calculation."""
        raise NotImplementedError(
            "Simulation preparation is missing for " + self.component_name + " (" + self.get_full_classname() + ")"
        )

    def set_prepared_series(self, prepared_series: PreparedSeriesStore) -> None:
        """Hands the component the calculation's prepared series, where it looks up its own results.

        Args:
            prepared_series: the store of the calculation the component runs in.
        """
        self.prepared_series = prepared_series

    def add_input(
        self,
        object_name: str,
        field_name: str,
        load_type: lt.LoadTypes,
        unit: lt.Units,
        mandatory: bool,
        *,
        fluid_loop: Optional[FluidLoopChannel] = None,
        energy_port: Optional[EnergyPort] = None,
    ) -> ComponentInput:
        """Adds an input definition; ``fluid_loop`` tags it as a leg of a fluid loop, ``energy_port`` as a port.

        An input takes one of the two or neither. ``energy_port`` books the energy arriving on the input in the
        component's balance (:mod:`hisim.contracts.energy_ports`), so a component that receives energy needs no output that
        copies the input.

        Raises:
            ComponentNameMismatchError: If ``object_name`` is not this component's name (:meth:`refuse_a_foreign_object_name`).
            FluidLoopError: If the tag does not fit the input (:meth:`hisim.contracts.energy_ports.FluidLoopChannel.check_fits`) or
                repeats one of the component's (:meth:`refuse_a_repeated_fluid_loop_tag`).
            ValueError: If the energy port does not fit the input (:class:`ComponentInput`).
        """
        self.refuse_a_foreign_object_name(object_name, field_name)
        myinput = ComponentInput(
            object_name, field_name, load_type, unit, mandatory, fluid_loop=fluid_loop, energy_port=energy_port
        )
        if fluid_loop is not None:
            self.refuse_a_repeated_fluid_loop_tag(fluid_loop, field_name)
        self.inputs.append(myinput)
        return myinput

    def add_output(
        self,
        object_name: str,
        field_name: str,
        load_type: lt.LoadTypes,
        unit: lt.Units,
        postprocessing_flag: Optional[List[Any]] = None,
        energy_port: Optional[EnergyPort] = None,
        output_description: Optional[str] = None,
        *,
        may_be_non_finite: bool = False,
        aggregation: Optional[lt.OutputAggregation] = None,
        fluid_loop: Optional[FluidLoopChannel] = None,
        statistic: Optional[StatisticTag] = None,
    ) -> ComponentOutput:
        """Adds an output definition; ``energy_port`` declares its role in the energy balance.

        ``may_be_non_finite`` declares that the output may hold NaN or infinite values; the check of the results
        after the run (the setup rule ``AR-01``, :mod:`hisim.setup_rules.results`) skips its column and fails the run on a NaN or an
        infinity in any other. ``aggregation`` declares how its time steps are combined into monthly values and a
        run total; left out, the unit decides (:meth:`hisim.loadtypes.OutputAggregation.of_unit`). ``fluid_loop``
        tags the output as a leg of one of the component's fluid loops; an output takes it or ``energy_port``, never
        both. ``statistic`` asks for the output's statistics in the balance report (:class:`~hisim.contracts.energy_ports.StatisticTag`).

        Raises:
            ComponentNameMismatchError: If ``object_name`` is not this component's name (:meth:`refuse_a_foreign_object_name`).
            ValueError: If ``output_description`` is missing, or the output's unit does not fit ``statistic``.
            FluidLoopError: If the tag does not fit the output (:meth:`hisim.contracts.energy_ports.FluidLoopChannel.check_fits`)
                or repeats one of the component's (:meth:`refuse_a_repeated_fluid_loop_tag`).
        """
        self.refuse_a_foreign_object_name(object_name, field_name)
        if output_description is None:
            raise ValueError("Missing an output description for " + object_name + " - " + field_name)
        log.debug("adding output: " + field_name + " to component " + object_name)
        outp = ComponentOutput(
            object_name,
            field_name,
            load_type,
            unit,
            postprocessing_flag,
            energy_port,
            output_description,
            component_id=self.config.component_id,
            display_config=self.my_display_config,
            may_be_non_finite=may_be_non_finite,
            aggregation=aggregation,
            fluid_loop=fluid_loop,
            statistic=statistic,
        )
        if fluid_loop is not None:
            self.refuse_a_repeated_fluid_loop_tag(fluid_loop, field_name)
        self.outputs.append(outp)
        return outp

    @typing.final
    def refuse_a_foreign_object_name(self, object_name: str, field_name: str) -> None:
        """Refuse a channel declared under any name but this component's own, :attr:`component_name`.

        A channel's ``object_name`` is how the wiring finds its source and how the results name its column, so it
        must be the component's runtime name, which is its config's ``component_id.key``. The plain
        ``component_id.name`` is not: an assembly member ``pv-east-PVSystem`` and its sibling ``pv-west-PVSystem`` share
        the name ``PVSystem``, and channels declared under it would carry both instances' values under one label. For
        example, ``self.add_output(self.config.component_id.name, ...)`` in a member imported under ``pv``/``east`` is
        refused here; ``self.add_output(self.component_name, ...)`` is what every component passes.

        Args:
            object_name: The name the channel is being declared under.
            field_name: The channel's name, for the message.

        Raises:
            ComponentNameMismatchError: If ``object_name`` differs from :attr:`component_name`.
        """
        if object_name != self.component_name:
            raise ComponentNameMismatchError(
                f"Component {type(self).__name__} '{self.component_name}' declares its channel '{field_name}' under the "
                f"name '{object_name}'; a channel belongs to the component that declares it, so pass "
                "self.component_name."
            )

    def refuse_a_repeated_fluid_loop_tag(self, tag: FluidLoopChannel, field_name: str) -> None:
        """Refuse a loop tag that one of the component's channels already carries, or a second loop of the same name.

        A port set has one channel per quantity, so two channels with one tag would leave the loop's flow or
        temperature ambiguous; and the component names each of its loops once, so two different
        :class:`~hisim.contracts.energy_ports.FluidLoop` objects with one name (one stating ``supplies=True``, the other
        ``False``) would be two loops the reports could not tell apart. For example, a buffer that tagged two inputs
        ``self.generator_loop.flow_in`` is refused at the second.

        Args:
            tag: The tag of the channel being declared.
            field_name: The channel's name, for the message.

        Raises:
            FluidLoopError: If a channel of this component carries the same tag, or a tag of another loop of the same
                name.
        """
        channels: List[Union[ComponentInput, ComponentOutput]] = [*self.inputs, *self.outputs]
        for channel in channels:
            other = channel.fluid_loop
            if other is None:
                continue
            if other == tag:
                raise FluidLoopError(
                    f"{self.component_name}.{field_name} and {self.component_name}.{channel.field_name} both carry "
                    f"the {tag.quantity.value} of the loop {tag.loop.name!r}; a loop has one channel per quantity."
                )
            if other.loop.name == tag.loop.name and other.loop != tag.loop:
                raise FluidLoopError(
                    f"{self.component_name}.{field_name} names a loop {tag.loop.name!r} that differs from the loop of "
                    f"that name {self.component_name}.{channel.field_name} carries ({tag.loop} against {other.loop}); "
                    "a component names each of its loops once."
                )

    def port_sets(self) -> Tuple["FluidLoopPortSet", ...]:
        """Return the component's port sets, its tagged channels grouped by fluid loop (:meth:`FluidLoopPortSet.group`).

        For example, a buffer behind a generator has three, ``generator``, ``secondary_generator`` and
        ``distribution``. The build's loop walk (:mod:`hisim.fluid_loops`) reads nothing else about a component's
        loops.

        Raises:
            FluidLoopError: If a loop is tagged by half (:meth:`FluidLoopPortSet.group`), which the build refuses
                first (setup rule ``FL-01``).
        """
        return FluidLoopPortSet.group(self.component_name, [*self.inputs, *self.outputs])

    def port_sets_in_the_energy_balance(self) -> Tuple["FluidLoopPortSet", ...]:
        """Return the port sets the energy balance books: all of :meth:`port_sets`, unless the component says otherwise.

        The build's loop walk reads :meth:`port_sets`, every loop the component is a member of. The balance reads
        these. A component whose balance cannot close books fewer by overriding this method, and is then drawn as
        undeclared; no component of HiSim does.

        Raises:
            FluidLoopError: If a loop is tagged by half (:meth:`FluidLoopPortSet.group`), which the build refuses
                first (setup rule ``FL-01``).
        """
        return self.port_sets()

    def connect_input(self, input_fieldname: str, src_object_name: str, src_field_name: str) -> None:
        """Connecting an input to an output."""
        if len(self.inputs) == 0:
            raise ValueError("The component " + self.component_name + " has no inputs.")
        if self.enable_logging:
            self.log_connections += [{
                "input_fieldname": input_fieldname,
                "src_object_name": src_object_name,
                "src_field_name": src_field_name,
            }]

        component_input: ComponentInput
        input_to_set = None
        for component_input in self.inputs:
            if component_input.field_name == input_fieldname:
                if input_to_set is not None:
                    raise ValueError(
                        "The input "
                        + input_fieldname
                        + " of the component "
                        + self.component_name
                        + " was already set."
                    )
                input_to_set = component_input
        if input_to_set is None:
            raise ValueError("The component " + self.component_name + " has no input with the name " + input_fieldname)
        input_to_set.src_object_name = src_object_name
        input_to_set.src_field_name = src_field_name

        if self.enable_logging:
            # write input and output connection to json file
            file_name = os.path.join(self.my_simulation_parameters.result_directory, "component_connections.json")

            dict_with_connection_information = {
                "From": {"Component": input_to_set.src_object_name, "Field": input_to_set.src_field_name},
                "To": {"Component": input_to_set.component_name, "Field": input_to_set.field_name},
            }

            try:
                # Validate that result_directory exists, create if it doesn't
                if not os.path.exists(self.my_simulation_parameters.result_directory):
                    os.makedirs(self.my_simulation_parameters.result_directory, exist_ok=True)

                if os.path.exists(file_name):
                    with open(file_name, mode="r+", encoding="utf-8") as file:
                        file.seek(os.stat(file_name).st_size - 1)
                        file.write(f",{json.dumps(dict_with_connection_information)}]")
                else:
                    with open(file_name, "a", encoding="utf-8") as file:
                        json.dump([dict_with_connection_information], file)
            except OSError as e:
                # Log warning instead of crashing
                log.warning(
                    f"Failed to write component connections to {file_name}: {e}. "
                    "Component connections will not be logged to file."
                )

    def connect_dynamic_input(self, input_fieldname: str, src_object: ComponentOutput) -> None:
        """For connecting an input to a dynamic output."""
        src_object_name = src_object.component_name
        src_field_name = src_object.field_name
        self.connect_input(
            input_fieldname=input_fieldname,
            src_object_name=src_object_name,
            src_field_name=src_field_name,
        )

    # added variable input length and loop to be able to set default connections in one line in a Python setup
    def connect_only_predefined_connections(self, *source_components):
        """Wrapper for default connections and connect with connections list."""
        for source_component in source_components:
            connections = self.get_default_connections(source_component)
            self.connect_with_connections_list(connections)

    def connect_with_connections_list(self, connections: List[ComponentConnection]) -> None:
        """Connect all inputs based on a connections list."""
        for connection in connections:
            src_name: str = typing.cast(str, connection.source_instance_name)
            self.connect_input(connection.target_input_name, src_name, connection.source_output_name)

    def get_default_connections(self, source_component: Component) -> List[ComponentConnection]:
        """Gets the default connections for this component."""
        source_classname: str = source_component.get_classname()
        target_classname: str = self.get_classname()

        if source_classname not in self.default_connections:
            raise ValueError(
                "No default connections for "
                + source_classname
                + " in the connections for "
                + target_classname
                + ". content:\n"
                + str(self.default_connections)
            )
        connections = self.default_connections[source_classname]
        new_connections: List[ComponentConnection] = []
        for connection in connections:
            connection_copy = dc.replace(connection)
            connection_copy.source_instance_name = source_component.component_name
            new_connections.append(connection_copy)
        return new_connections

    def default_source_classes_for(self, input_name: str) -> Tuple[str, ...]:
        """Return the sorted class names of components whose default connections feed ``input_name``."""
        return tuple(
            sorted(
                source_class
                for source_class, connections in self.default_connections.items()
                if any(connection.target_input_name == input_name for connection in connections)
            )
        )

    def get_input_definitions(self) -> List[ComponentInput]:
        """Gets the input definitions."""
        return self.inputs

    def get_outputs(self) -> List[ComponentOutput]:
        """Delivers a list of outputs."""
        if len(self.outputs) == 0:
            raise ValueError("Error: Component " + self.component_name + " has no outputs defined")
        return self.outputs

    #: Set on a component that models no physical device -- a signal generator, a summation
    #: node, a demonstration transformer. Such a component has no indicators of its own, so
    #: :meth:`get_component_kpi_entries` returns an empty list instead of refusing. Never set it on
    #: a component whose KPI model has simply not been written.
    MODELS_NO_DEVICE: ClassVar[bool] = False

    def get_cost_facts(self) -> Optional[ComponentCostFacts]:
        """Return cost-relevant facts for the lifecycle cost engine, or None (roadmap/cost_spec.md §3.3).

        Components declare, the engine computes: no prices, no discounting, no dataframe
        access here. The default (None) means "this component contributes no cost facts" —
        controllers, weather and occupancy simply don't override this hook. It does *not* mean
        "not part of the cost model": that is decided by `cost_relevance` alone, and a component
        returning None while declaring `PRICED` is a hard failure rather than a free device.

        Called once per component after the simulation, via
        `hisim.economics.adapter.extract_cost_facts` (which falls back to a compatibility table for
        components that have not adopted this hook); the returned facts become one priced subject
        of every perspective. An overriding component states what it *is* (asset class, size and unit,
        technical attributes) and at most a per-field override where it genuinely knows better
        than the cost database — never a price it computed itself. Which of the two behaviors is
        expected is declared by the class attribute `cost_relevance` above, so a forgotten
        override is caught by the completeness check instead of silently dropping the component
        from the cost report. That declaration is mandatory: see `cost_relevance` for the two
        places an undeclared component aborts.
        """
        return None

    def get_weather_years(self) -> Optional[Tuple[int, ...]]:
        """Return the calendar years of the weather data this component gives the run, or None if it gives none.

        Only a weather source overrides this. For example, a weather that read a file of 2019 answers ``(2019,)``, also
        in a run of the calendar year 2026. The lifecycle costs record the year, so that stages simulated with
        different weather are not compared.

        Returns:
            The years in ascending order; ``()`` for weather without a known calendar year, such as a test reference
            year; None for a component that is no weather source.
        """
        return None

    def get_component_kpi_entries(
        self,
        all_outputs: List,  # pylint: disable=unused-argument
        postprocessing_results: pd.DataFrame,  # pylint: disable=unused-argument
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list.

        Refuses unless the component has declared :attr:`MODELS_NO_DEVICE`, in which case it has no
        indicators of its own and contributes none. The comment this replaces said the empty list
        was the intent for an unimplemented method, and the code beneath it raised -- the two had
        disagreed long enough that setups built from indicator-less components could not compute
        KPIs at all.
        """
        if self.MODELS_NO_DEVICE:
            return []
        raise NotImplementedError(f"{self.component_name} has no kpis implemented.")

    def component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Return this component's KPI entries, each of them naming this component as its source.

        Callers use this rather than :meth:`get_component_kpi_entries` directly, because an entry
        has to know which component produced it and the overridable method cannot be relied on to
        say so: the source name is what tells two instances of one class apart once their entries
        meet in one building's KPI collection, and roughly forty components build their entries by
        hand, so leaving the field to them means every one of them is one forgotten argument away
        from a KPI that silently overwrites its sibling. Stamping it here, on the instance that
        knows its own name, makes the field a property of the collection rather than of each
        component's discipline. An entry that already carries a source keeps it, so a component that
        reports on behalf of another one (the energy management system) is not relabelled.

        The source is the structured address :meth:`kpi_source` builds (``kpi_address_spec.md``);
        the deprecated ``name_of_source_component`` is kept for one release as the same string as
        ``source.name``.

        Args:
            all_outputs: Every output of the simulation, as the KPI methods expect them.
            postprocessing_results: The result time series, column-aligned with ``all_outputs``.

        Returns:
            List[KpiEntry]: the component's entries, each with ``source`` and
            ``name_of_source_component`` filled in.

        Raises:
            ValueError: If an entry names a source component by the deprecated field alone, or by
                both fields with different names: the field is filled from ``source`` and no
                longer written by components, so such an entry is a defect.
        """
        kpi_entries = self.get_component_kpi_entries(
            all_outputs=all_outputs, postprocessing_results=postprocessing_results
        )
        own_source = self.kpi_source()
        for kpi_entry in kpi_entries:
            if kpi_entry.source is None:
                if kpi_entry.name_of_source_component not in (None, own_source.name):
                    raise ValueError(
                        f"{self.component_name} reports the KPI '{kpi_entry.name}' for "
                        f"'{kpi_entry.name_of_source_component}' by name only. An entry reported on "
                        "behalf of another component carries that component's KpiSource."
                    )
                kpi_entry.source = own_source
            kpi_entry.require_consistent_source(where=self.component_name)
        return kpi_entries

    def kpi_source(self) -> KpiSource:
        """The structured address this component's KPI entries carry as their ``source``.

        Returns:
            :meth:`KpiSource.for_component` of this component's identity and display config.
        """
        return KpiSource.for_component(self.component_id, self.my_display_config)

    def run_record(
        self,
        *,
        all_outputs: Optional[Sequence[ComponentOutput]] = None,
        postprocessing_results: Optional[pd.DataFrame] = None,
        include_kpis: bool = False,
        output_records: Optional[Mapping[int, ComponentOutputRecord]] = None,
    ) -> ComponentRunRecord:
        """Freeze this component's metadata, ports, wiring, and optional KPIs into a plain :class:`ComponentRunRecord`.

        Args:
            all_outputs: Every output of the run, in column order; read only with ``include_kpis``.
            postprocessing_results: The result table of the run; read only with ``include_kpis``.
            include_kpis: Whether to calculate the component's KPI entries; without it ``kpi_entries`` is None.
            output_records: The records made already, by the ``id`` of their live output, so that one output has one
                record in the whole run; an output that is not in it gets a new record.

        Returns:
            The record.

        Raises:
            ValueError: If ``include_kpis`` is set without the outputs or the results.
            ComponentKindNotDeclaredError: If the class inherits more than one kind base class.
        """
        frozen_outputs = tuple(
            output_records[id(output)]
            if output_records is not None and id(output) in output_records
            else output.to_record()
            for output in self.outputs
        )
        frozen_inputs = tuple(component_input.to_record(output_records) for component_input in self.inputs)
        stated_exemption = getattr(type(self), "ENERGY_PORTS_EXEMPT_BECAUSE", None)
        kpi_entries: Optional[Tuple[KpiEntry, ...]] = None
        if include_kpis:
            if all_outputs is None or postprocessing_results is None:
                raise ValueError(
                    f"Component.run_record(include_kpis=True) for '{self.component_name}' requires all_outputs and postprocessing_results."
                )
            kpi_entries = tuple(
                self.component_kpi_entries(all_outputs=list(all_outputs), postprocessing_results=postprocessing_results)
            )
        return ComponentRunRecord(
            component_name=self.component_name,
            component_id=self.component_id,
            class_name=self.get_classname(),
            component_kind=ComponentKinds.optional_kind_of(type(self)),
            energy_ports_exempt_because=stated_exemption if isinstance(stated_exemption, str) else None,
            outputs=frozen_outputs,
            inputs=frozen_inputs,
            metered_exchanges=MeteredExchange.declared_by(self),
            port_sets=tuple(port_set.to_record() for port_set in self.port_sets()),
            balance_port_sets=tuple(port_set.to_record() for port_set in self.port_sets_in_the_energy_balance()),
            kpi_entries=kpi_entries,
        )

    def i_save_state(self) -> None:
        """Abstract. Gets called at the beginning of a timestep to save the state."""
        raise NotImplementedError()

    def i_restore_state(self) -> None:
        """Abstract. Restores the state of the component. Can be called many times while iterating."""
        raise NotImplementedError()

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Performs the actual calculation."""
        raise NotImplementedError()

    def write_to_report(self) -> Any:
        """Abstract function for writing the report entry for this component."""
        raise NotImplementedError("In " + self.component_name)

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Abstract. Gets called after the iterations are finished at each time step for potential debugging purposes."""
        pass


class StatelessComponent(Component):
    """Base class for components that hold no mutable per-timestep state.

    A :class:`StatelessComponent` has no internal state that changes across the
    save/restore cycle of the convergence loop, so the state-management hooks
    :meth:`Component.i_save_state` and :meth:`Component.i_restore_state` are
    no-ops.  Subclasses that introduce mutable state should inherit from
    :class:`Component` directly and implement those hooks explicitly.

    Because stateless components also typically have nothing to precompute,
    :meth:`Component.i_prepare_simulation` is overridden with a no-op default
    here; a subclass that needs pre-simulation setup should override it.  The
    optional :meth:`Component.i_doublecheck` hook already has a no-op default
    in :class:`Component` and is inherited unchanged.
    """

    def i_save_state(self) -> None:
        """No-op: a stateless component has no internal state to cache."""

    def i_restore_state(self) -> None:
        """No-op: a stateless component has no internal state to restore."""

    def i_prepare_simulation(self) -> None:
        """No-op: a stateless component performs no pre-simulation setup by default."""


class DataSourceComponent(Component):
    """The kind base class of a data source: a component that reads nothing from other components.

    A data source provides data the simulation does not change, such as the weather, an occupancy profile from the
    LoadProfileGenerator or a CSV time series. Its outputs for a time step are the same in every pass of that step.
    For example, ``class Weather(DataSourceComponent)``. The simulator evaluates the data sources first in every
    pass, so every other component reads this step's values
    (:attr:`hisim.evaluation_order.EvaluationOrder.KINDS`).

    The class adds no behaviour: inheriting it is the declaration of the kind, which
    :meth:`ComponentKinds.of` reads. The contract is in ``system_docs/component_design_principles.md`` §A.
    """

    COMPONENT_KIND: ClassVar[ComponentKind] = ComponentKind.DATA_SOURCE


class L2ControllerComponent(Component):
    """The kind base class of an L2 controller: a component that coordinates devices through their L1 controllers.

    An L2 controller, such as the energy management system, reads anything except meters and sends incentive
    signals (priorities, prices, set-point shifts) to L1 controllers, never a command to a device. For example,
    ``class L2GenericEnergyManagementSystem(DynamicComponent, L2ControllerComponent)``. The simulator evaluates the
    L2 controllers after the data sources and before the L1 controllers, so a signal reaches the L1 controllers in
    the same pass, and each L2 controller after the L2 controllers it reads (:class:`hisim.evaluation_order.L2Order`).

    The class adds no behaviour: inheriting it is the declaration of the kind, which
    :meth:`ComponentKinds.of` reads. The contract is in ``system_docs/component_design_principles.md`` §A.
    """

    COMPONENT_KIND: ClassVar[ComponentKind] = ComponentKind.L2_CONTROLLER


class L1ControllerComponent(Component):
    """The kind base class of an L1 controller: a component that commands exactly one device.

    An L1 controller decides on/off, mode, set point and run fraction of its one device (a physics component), from
    data sources, the sensor values of physics, the signals of L2 controllers and its own committed state, that is
    the state it saved at the start of the step. For example, ``class ElectricHeatingController(L1ControllerComponent)``;
    a controller that declares its memory as one state adds
    :class:`hisim.explicit_state_controller.ExplicitStateController` before the kind base.
    The name differs from :class:`hisim.components.controller_l1_generic_ev_charge.L1Controller`, the electric car's
    charge controller, which is one such class. The simulator evaluates the L1 controllers after the L2 controllers
    and before the physics, so a command reaches its device in the same pass.

    The class adds no behaviour: inheriting it is the declaration of the kind, which
    :meth:`ComponentKinds.of` reads. The contract is in ``system_docs/component_design_principles.md`` §A.
    """

    COMPONENT_KIND: ClassVar[ComponentKind] = ComponentKind.L1_CONTROLLER


class PhysicsComponent(Component):
    """The kind base class of physics: a component that simulates a device and decides nothing.

    A physics component, such as a heat pump, a storage tank, a building or a battery, reads data sources, the port
    quantities of the physics it is connected to and the commands of its L1 controller, and enforces only its own
    physical and safety limits. For example, ``class GenericBoiler(PhysicsComponent)``. The simulator evaluates the
    physics after the controllers; within the physics, every device an L1 controller commands goes before the other
    physics that controller reads (:class:`hisim.evaluation_order.PhysicsOrder`).

    The class adds no behaviour: inheriting it is the declaration of the kind, which
    :meth:`ComponentKinds.of` reads. The contract is in ``system_docs/component_design_principles.md`` §A.
    """

    COMPONENT_KIND: ClassVar[ComponentKind] = ComponentKind.PHYSICS


class MeterComponent(Component):
    """The kind base class of a meter: a component that reads port quantities for the reports, and nothing reads it.

    A meter, such as the electricity, gas, heat or fuel meter, sums the port quantities of physics for the KPIs and
    the post-processing and never acts on what it reads. For example,
    ``class ElectricityMeter(DynamicComponent, MeterComponent)``. The simulator evaluates the meters last in every
    pass, after everything they read. Nothing in the simulation reads a meter, except the listed exceptions of bead
    hisim-repo-cleanup-o6a.22, so no other component waits for it; such an exception reads the meter's value of the pass before,
    which costs passes but not the converged value.

    The class adds no behaviour: inheriting it is the declaration of the kind, which
    :meth:`ComponentKinds.of` reads. The contract is in ``system_docs/component_design_principles.md`` §A.
    """

    COMPONENT_KIND: ClassVar[ComponentKind] = ComponentKind.METER


class ComponentKindNotDeclaredError(TypeError):
    """A component class inherits no kind base class, or more than one, so the simulator cannot place it in a pass.

    For example, a class derived from :class:`Component` or :class:`StatelessComponent` alone has no kind. Raised by
    :meth:`ComponentKinds.of` when a class without one kind is looked up. A run never gets that far: the setup rule
    ``CB-01`` (``hisim/setup_rules/components.py``) refuses such a class first thing, before the run prepares
    anything.
    """


class ComponentKinds:
    """The five kind base classes, and the lookup that finds the one a component class inherits.

    A component's *kind* is its role in a simulation: data source, L2 controller, L1 controller, physics or meter
    (``system_docs/component_design_principles.md`` §A). A class states it by inheriting exactly one kind base
    class, for example ``class Battery(PhysicsComponent)``, or, combined with a base that adds behaviour,
    ``class Transformer(StatelessComponent, PhysicsComponent)``. Bases such as :class:`StatelessComponent`,
    ``DynamicComponent`` and test doubles may have no kind; only a class added to a simulator needs one, so the
    kind is looked up there and not checked when a class is defined.
    """

    #: The kind base classes. Their order here has no meaning; the evaluation order is stated by
    #: :attr:`hisim.evaluation_order.EvaluationOrder.KINDS`.
    BASES: ClassVar[Tuple[Type[Component], ...]] = (
        DataSourceComponent,
        L2ControllerComponent,
        L1ControllerComponent,
        PhysicsComponent,
        MeterComponent,
    )

    @classmethod
    def problem(cls, component_class: type) -> Optional[str]:
        """Return why a class has no one kind, or ``None`` when it inherits exactly one kind base class.

        For example, a class derived from :class:`StatelessComponent` alone gives ``The component class
        tests.Probe must inherit exactly one kind base class of [...] from hisim.component; it inherits none.``, and
        ``Weather`` gives ``None``. The build refuses such a class with the setup rule ``CB-01``
        (``hisim/setup_rules/components.py``), and :meth:`of` refuses a lookup of it with the same sentence.

        Args:
            component_class: The component class to look at; any class, so that a stand-in is judged, not crashed on.

        Returns:
            The sentence, or ``None``.
        """
        kinds = [base for base in component_class.__mro__ if base in cls.BASES]
        if len(kinds) == 1:
            return None
        found = "none" if not kinds else ", ".join(kind.__name__ for kind in kinds)
        return (
            f"The component class {component_class.__module__}.{component_class.__name__} must inherit exactly "
            f"one kind base class of {[kind.__name__ for kind in cls.BASES]} from hisim.component; it inherits "
            f"{found}."
        )

    @classmethod
    def of(cls, component_class: Type[Component]) -> Type[Component]:
        """Return the kind base class a component class inherits.

        For example, ``ComponentKinds.of(Weather)`` returns :class:`DataSourceComponent`, and
        ``ComponentKinds.of(ElectricityMeter)`` returns :class:`MeterComponent`, found through ``DynamicComponent``
        in its bases. A kind base class is its own kind.

        Args:
            component_class: The component class to look up.

        Returns:
            The one class of :attr:`BASES` in the method resolution order of ``component_class``.

        Raises:
            ComponentKindNotDeclaredError: If ``component_class`` inherits no kind base class, or more than one
                (:meth:`problem`).
        """
        problem = cls.problem(component_class)
        if problem is not None:
            raise ComponentKindNotDeclaredError(problem)
        return next(base for base in component_class.__mro__ if base in cls.BASES)

    @classmethod
    def kind_of(cls, component_class: Type[Component]) -> ComponentKind:
        """Return the kind of ``component_class`` as a plain value, for example ``ComponentKind.DATA_SOURCE`` for ``Weather``.

        Args:
            component_class: The component class to look up.

        Returns:
            The kind its one kind base class sets.

        Raises:
            ComponentKindNotDeclaredError: If the class inherits no kind base class, or more than one (:meth:`of`).
        """
        return cls.of(component_class).COMPONENT_KIND

    @classmethod
    def optional_kind_of(cls, component_class: Type[Component]) -> Optional[ComponentKind]:
        """Return the kind of ``component_class`` (:meth:`kind_of`), or None for a class without any, as a test double.

        Args:
            component_class: The component class to look up.

        Returns:
            The kind, or None.

        Raises:
            ComponentKindNotDeclaredError: If the class inherits more than one kind base class.
        """
        return cls.kind_of(component_class) if any(base in cls.BASES for base in component_class.__mro__) else None


@dataclass
class Coordinates:
    """Geographic coordinates of a location.

    Both fields are angular positions expressed in decimal degrees.
    """

    latitude_in_degrees: float
    longitude_in_degrees: float
