"""Wraps components for use in the simulator."""

from __future__ import annotations

import dataclasses
import enum
import numbers
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

import hisim.component as cp
import hisim.loadtypes as lt
from hisim import log
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.cost_facts import ComponentCostFacts, CostRelevance, EnergyFlowFacts
from hisim.contracts.economics_input import ComponentEconomicsRecord
from hisim.units import Quantity


class ComponentWrapper:
    """Wraps a Component for use in the simulator.

    Manages the component's inputs and outputs, registers outputs in the
    global list, connects inputs to matching outputs, and delegates state
    save/restore and simulation calls to the wrapped component.
    """

    def __init__(self, component: cp.Component, is_cachable: bool, connect_automatically: bool) -> None:
        """Initialize the wrapper with a component and caching/connect flags.

        Args:
            component: The Component instance to wrap.
            is_cachable: Whether the component's simulation results may be cached.
            connect_automatically: Whether inputs should be connected automatically
                during wiring.
        """
        self.my_component: cp.Component = component
        self.component_inputs: list[cp.ComponentInput] = []
        self.component_outputs: list[cp.ComponentOutput] = []
        #: Identities of the ports the component had when it was registered. A dynamic component
        #: grows its dispatch outputs later, while it is being wired, and those have to be
        #: registered too; the ports seen here were already offered once and are not offered
        #: again, so an output deliberately skipped at registration stays skipped.
        self._outputs_present_at_registration: set[int] = set()
        # self.cachedict: = {}
        self.is_cachable: bool = is_cachable
        self.connect_automatically: bool = connect_automatically

    def clear(self) -> None:
        """Clears properties to help with saving memory."""
        del self.my_component
        del self.component_inputs
        del self.component_outputs

    @staticmethod
    def _freeze_config_scalars(config: Any) -> Tuple[Tuple[str, Any], ...]:
        """Return the plain values of a resolved configuration as ``(name, value)`` pairs, without keeping the configuration.

        Its fields and its public properties count where their value is a number, a text, a truth value, an enum member or
        ``None``; a quantity gives its number. A property counts because it can hold what a unit is priced by. For example,
        an air conditioner states its rating points, and the size it is sold by is the property
        ``nominal_cooling_power_in_watt``.

        Args:
            config: The configuration of a component, or ``None``.

        Returns:
            The pairs, the fields in their order and then the properties by name.
        """
        if config is None:
            return ()
        raw_items = (
            ((field.name, getattr(config, field.name)) for field in dataclasses.fields(config))
            if dataclasses.is_dataclass(config)
            else vars(config).items()
            if hasattr(config, "__dict__")
            else ()
        )
        properties = sorted(
            {name for cls in type(config).__mro__ for name, attribute in vars(cls).items() if isinstance(attribute, property)}
        )
        frozen: List[Tuple[str, Any]] = []
        for name, value in (*raw_items, *((name, getattr(config, name)) for name in properties if not name.startswith("_"))):
            if name.startswith("_"):
                continue
            if isinstance(value, (bool, int, float, str, type(None), enum.Enum)):
                frozen.append((name, value))
            elif isinstance(value, numbers.Real):
                frozen.append((name, float(value)))
            elif isinstance(value, Quantity):
                frozen.append((name, float(value.value)))
        return tuple(frozen)

    @staticmethod
    def _freeze_output_constants(component_class: type) -> Tuple[Tuple[str, str], ...]:
        """Freeze public string class constants of a component class as ``(name, value)`` pairs."""
        constants: Dict[str, str] = {}
        for cls in reversed(component_class.__mro__):
            for name, value in vars(cls).items():
                if not name.startswith("_") and isinstance(value, str):
                    constants[name] = value
        return tuple(constants.items())

    def economics_record(
        self,
        all_outputs: Sequence[Any],
        results: pd.DataFrame,
    ) -> ComponentEconomicsRecord:
        """Freeze this wrapped component's economics declarations and scalars into :class:`ComponentEconomicsRecord`."""
        component = self.my_component
        component_class = type(component)
        relevance: CostRelevance = getattr(component_class, "cost_relevance", CostRelevance.UNDECLARED)
        declared_cost_facts: Optional[ComponentCostFacts] = None
        declared_cost_facts_error: Optional[str] = None
        declared_energy_flow_facts: Optional[EnergyFlowFacts] = None
        declared_energy_flow_facts_error: Optional[str] = None
        if relevance not in (CostRelevance.UNDECLARED, CostRelevance.FREE_OF_COST):
            cost_getter = getattr(component, "get_cost_facts", None)
            if cost_getter is not None:
                try:
                    declared_cost_facts = cost_getter()
                except NotImplementedError:
                    declared_cost_facts = None
                except CostDataError as err:
                    declared_cost_facts_error = str(err)
            flow_getter = getattr(component, "get_energy_flow_facts", None)
            if flow_getter is not None:
                try:
                    declared_energy_flow_facts = flow_getter(list(all_outputs), results)
                except NotImplementedError:
                    declared_energy_flow_facts = None
                except CostDataError as err:
                    declared_energy_flow_facts_error = str(err)
        contract = getattr(component, "contract", None)
        capacity_charge = getattr(contract, "capacity_charge", None)
        carrier = getattr(contract, "carrier", None)
        minutes = getattr(capacity_charge, "billing_interval_in_minutes", None)
        billing_interval = (carrier, int(minutes)) if carrier is not None and minutes is not None else None
        declared_weather_years: Optional[Tuple[int, ...]] = None
        weather_years_getter = getattr(component, "declared_weather_years", None)
        if callable(weather_years_getter):
            raw_years = weather_years_getter()
            declared_weather_years = () if raw_years is None else tuple(sorted(raw_years))
        return ComponentEconomicsRecord(
            component_name=component.component_name,
            class_name=component_class.__name__,
            class_module=component_class.__module__,
            cost_relevance=relevance,
            kpi_source=component.kpi_source(),
            declared_cost_facts=declared_cost_facts,
            declared_cost_facts_error=declared_cost_facts_error,
            declared_energy_flow_facts=declared_energy_flow_facts,
            declared_energy_flow_facts_error=declared_energy_flow_facts_error,
            config_scalars=self._freeze_config_scalars(getattr(component, "config", None)),
            output_constants=self._freeze_output_constants(component_class),
            capacity_billing_interval=billing_interval,
            declared_weather_years=declared_weather_years,
        )

    def register_component_outputs(
        self, all_outputs: list[cp.ComponentOutput], wrapped_components_so_far: list[ComponentWrapper]
    ) -> None:
        """Register the wrapped component's outputs in the global outputs list.

        Filters out dynamic outputs whose source component has not yet been
        wrapped, assigns each remaining output a global index, and appends it
        to both the global list and this wrapper's component_outputs.

        Args:
            all_outputs: Global list of all ComponentOutput objects registered so far.
            wrapped_components_so_far: ComponentWrappers already registered, used to
                check whether dynamic-output source components exist.

        An output whose full name is registered already is registered again; the setup rule
        ``CB-03`` (``hisim/setup_rules/components.py``) refuses it before the first step.
        """

        log.debug(f"Registering component outputs on {self.my_component.component_name}")

        # Collect classnames of already wrapped components once
        wrapped_class_names_so_far = {component.my_component.get_classname() for component in wrapped_components_so_far}

        # Filter dynamic outputs if present and remove those which do not have a corresponding source component
        if hasattr(self.my_component, "my_component_outputs"):
            dynamic_outputs = self.my_component.my_component_outputs
            filtered_outputs = []
            for dynamic_output in dynamic_outputs:
                if (
                    dynamic_output.source_component_class
                    and dynamic_output.source_component_class not in wrapped_class_names_so_far
                ):
                    log.debug(
                        f"Dynamic output {dynamic_output.source_output_field_name} cannot be registered because its source component "
                        f"{dynamic_output.source_component_class} is not wrapped yet. "
                        f"Wrapped components so far: {wrapped_class_names_so_far}. "
                        "Therefore, this dynamic output will be skipped."
                    )
                    continue
                filtered_outputs.append(dynamic_output)
            # Return the filtered dynamic outputs to the component
            self.my_component.my_component_outputs = filtered_outputs

        # register and process the output column
        outputs = self.my_component.get_outputs()
        self._outputs_present_at_registration = {id(output) for output in outputs}
        for output in outputs:
            if (
                output.source_component_class is not None
                and output.source_component_class not in wrapped_class_names_so_far
            ):
                log.debug(
                    f"Component output {output.full_name} cannot be registered because its source component "
                    f"{output.source_component_class} is not wrapped yet. "
                    f"Wrapped components so far: {wrapped_class_names_so_far}. "
                    "Therefore, this output will be skipped."
                )
                continue  # skip this output, because the source component is not wrapped yet
            self._register_output(output, all_outputs)

    def _register_output(self, output: cp.ComponentOutput, all_outputs: list[cp.ComponentOutput]) -> None:
        """Gives one output its global index and adds it to the global and the wrapper's list.

        The single place a port becomes a result column, so that registering a port the component
        grew while it was wired cannot drift from registering one it was born with. Two outputs of
        one full name are both registered: the setup rule ``CB-03``
        (``hisim/setup_rules/components.py``) refuses them together with every other fault of the
        build, before the first step.

        Args:
            output: The output to register.
            all_outputs: Global list of all ComponentOutput objects registered so far.
        """
        # set the global index of the output column
        output.global_index = len(all_outputs)
        # add the output column to the global list of outputs
        all_outputs.append(output)
        self.component_outputs.append(output)
        log.debug(f"Registered output {output.full_name}")

    def register_outputs_grown_while_wiring(self, all_outputs: list[cp.ComponentOutput]) -> None:
        """Register the outputs the component grew after it was added to the simulator.

        A dynamic component's dispatch outputs belong to the participants it actually steers, so
        they cannot all exist when the component is added: the participants are resolved later,
        when the simulator applies the default connections, and the ports for them are created
        there. Whatever appeared since registration is registered here, before the values vector
        is sized from the global output list, so a port grown while wiring is a result column like
        any other. Ports that already existed at registration are not reconsidered — one that was
        skipped then, because the component it names is not in this run, stays skipped.

        Args:
            all_outputs: Global list of all ComponentOutput objects registered so far.
        """
        for output in self.my_component.get_outputs():
            if id(output) in self._outputs_present_at_registration:
                continue
            self._outputs_present_at_registration.add(id(output))
            self._register_output(output, all_outputs)
            log.debug(f"The output {output.full_name} was grown while wiring")

    def register_component_inputs(self, global_column_dict: dict[str, cp.ComponentInput]) -> None:
        """Register the wrapped component's inputs from the global column dict.

        Args:
            global_column_dict: Mapping from input full name to ComponentInput
                containing all inputs registered across all components.
        """

        log.debug(f"Registering component inputs for {self.my_component.component_name}")
        # look up input columns and cache, so we only have the correct columns saved
        input_columns: list[cp.ComponentInput] = self.my_component.get_input_definitions()
        for col in input_columns:
            global_column_entry = global_column_dict[col.fullname]
            self.component_inputs.append(global_column_entry)

    def save_state(self) -> None:
        """Saves the state.

        This gets called at the beginning of a timestep and wraps the i_save_state
        i_save_state should always cache the current state at the beginning of a time step.
        """
        self.my_component.i_save_state()

    def doublecheck(self, timestep: int, single_time_step_values: cp.SingleTimeStepValues) -> None:
        """Delegate to the component's i_doublecheck for optional post-iteration checks.

        Args:
            timestep: The current simulation timestep index.
            single_time_step_values: The converged values for this timestep.
        """
        self.my_component.i_doublecheck(timestep, single_time_step_values)

    def restore_state(self) -> None:
        """Wrapper for i_restore_state.

        Gets called at the beginning of every iteration to return to the state at the beginning of the iteration.
        """
        self.my_component.i_restore_state()

    def calculate_component(self, timestep: int, single_time_step_values: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Delegate to the component's i_simulate for one simulation step.

        Args:
            timestep: The current simulation timestep index.
            single_time_step_values: The values vector for this timestep, read from
                and written to by the component.
            force_convergence: Whether to force convergence regardless of the
                component's internal convergence check.
        """
        self.my_component.i_simulate(timestep, single_time_step_values, force_convergence)

    def prepare_calculation(self) -> None:
        """Wrapper for i_prepare_calculation."""
        log.information(f"Preparing {self.my_component.component_name} for simulation.")
        self.my_component.i_prepare_simulation()

    def connect_inputs(self, all_outputs: list[cp.ComponentOutput]) -> None:
        """Connect each of the component's inputs to the global output it names.

        An input names its source by the source component's name and the output's field name; the
        output of that name, if one is registered, becomes the input's ``source_output``. Whether the
        connection is sound is judged afterwards, by the setup rules of the built system
        (``hisim/setup_rules/components.py``), which refuse every fault of the build at once before
        the first step: ``CB-04`` two concretely differing load types, ``CB-05`` two concretely
        differing units, ``CB-06`` a mandatory input that names no registered output. Two cases are
        only logged here: a unit ``Units.ANY`` on one side only (the units might not fit), and a
        mandatory input marked ``allow_unconnected_mandatory`` that stays unconnected.

        Args:
            all_outputs: Global list of all ComponentOutput objects to match against.
        """

        # Returns a List of ComponentInputs
        self.my_component.get_input_definitions()

        # Loop through lists of inputs of self component
        for component_input in self.my_component.inputs:
            # Adds to the ComponentInput List of ComponentWrapper
            self.component_inputs.append(component_input)

            # Loop through all the existent component outputs in the current simulation
            for global_output in all_outputs:
                # Check if ComponentOutput and ComponentInput match
                if (
                    global_output.component_name == component_input.src_object_name
                    and global_output.field_name == component_input.src_field_name
                ):
                    # A unit Units.ANY on one side only connects, with a warning; two concretely differing load types
                    # or units connect too, and the setup rules CB-04 and CB-05 refuse them before the first step.
                    if component_input.unit != global_output.unit and lt.Units.ANY in (component_input.unit, global_output.unit):
                        log.warning(
                            f"The input {component_input.field_name} (cp: {component_input.component_name}, unit: {component_input.unit}) "
                            f"and output {global_output.field_name}(cp: {global_output.component_name}, unit: {global_output.unit}) "
                            f"might not have compatible units."
                        )
                    # Connect, i.e, save ComponentOutput in ComponentInput
                    component_input.source_output = global_output
                    global_output.is_read = True
                    log.debug(f"Connected input '{component_input.fullname}' to '{global_output.full_name}'")

            # A mandatory input that stays unconnected is refused by the setup rule CB-06, unless it may stay so
            if component_input.is_mandatory and component_input.source_output is None and component_input.allow_unconnected_mandatory:
                log.warning(
                    f"The input {component_input.field_name} (cp: {component_input.component_name}, "
                    f"unit: {component_input.unit}) is not connected to any ComponentOutput. "
                    "This mandatory input is marked as allow_unconnected_mandatory, so the simulation proceeds without it. "
                    "Likely, the source component does not provide this output in the current configuration."
                )
