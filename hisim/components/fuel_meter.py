"""Fuel meter module to measure energy consumption for all fuel types except gas (natural and hydrogen) and electricity."""

from dataclasses import dataclass
from typing import ClassVar, Dict, List, Optional, Tuple

import pandas as pd
from dataclasses_json import dataclass_json

from hisim import component as cp, loadtypes as lt
from hisim.component import ComponentInput
from hisim.config import ComponentID, ConfigBase, DisplayConfig, Sizable, Size, SizingLaw, concrete, preset, sized_field
from hisim.config.channels import DispatchRule, DynamicConnectionChannel, PortTypeCompatibility, ResolvedDynamicConnection
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.dynamic_component import DynamicComponent, DynamicComponentConnection, DynamicConnectionInput, DynamicConnectionOutput
from hisim.energy_port import EnergyPort, MeteredExchange
from hisim.simulationparameters import SimulationParameters


@dataclass_json
@dataclass
class FuelMeterConfig(ConfigBase):
    """Fuel Meter Config.

    Holds the component identity, the fuel this meter measures (oil, pellets, wood chips or
    district heat) and the heating value and density of that fuel. The named default is
    :meth:`preset_standard`, and it leaves all three ``AUTO``: a meter accounts what the generator beside it burns, so the carrier and the
    two constants are copied off that generator's configuration rather than stated a second
    time. A system whose generator states none of them pins them instead.
    """

    MAIN_CLASS = "hisim.components.fuel_meter.FuelMeter"

    #: Sizing law of ``fuel_loadtype``: the carrier is copied from the generator that feeds this
    #: meter, which contributes it as the ``energy_carrier`` fact. An oil boiler beside a meter
    #: configured for wood chips is what the copy makes unstateable.
    CARRIER_LAW: ClassVar[SizingLaw] = Size.ENERGY_CARRIER

    #: Sizing law of ``heating_value_of_fuel_in_kwh_per_liter``: copied from the generator, which
    #: derives it from its carrier **and** its boiler type -- the higher heating value for a
    #: condensing boiler, the lower one for a conventional one -- so the meter cannot derive it
    #: from its own carrier alone.
    HEATING_VALUE_LAW: ClassVar[SizingLaw] = Size.HEATING_VALUE_OF_FUEL_IN_KWH_PER_LITER

    #: Sizing law of ``fuel_density_in_kg_per_m3``: copied from the same generator, which reads it
    #: out of ``PhysicsConfig`` for the carrier it burns.
    DENSITY_LAW: ClassVar[SizingLaw] = Size.FUEL_DENSITY_IN_KG_PER_M3

    component_id: ComponentID
    #: The fuel this meter measures. Sizable: left ``AUTO`` it is copied from the generator by
    #: :data:`CARRIER_LAW`.
    fuel_loadtype: Sizable[lt.LoadTypes] = sized_field(rule=CARRIER_LAW, value_type=lt.LoadTypes)
    #: Heating value of the fuel. No calculation reads it: the KPIs of the meter are in kWh, and the cost engine bills
    #: every carrier in kWh and converts a quote in EUR/l or EUR/t itself, by the heating value of `PhysicsConfig`.
    #: Sizable and optional: left ``AUTO`` it is copied from the generator by
    #: :data:`HEATING_VALUE_LAW`, and ``None`` is a legitimate value -- district heat burns
    #: nothing -- which is why the declaration says ``optional=True``. A generator that
    #: contributes the fact as ``None`` therefore resolves this field to ``None``; the
    #: district heating setup states nothing here.
    heating_value_of_fuel_in_kwh_per_liter: Sizable[Optional[float]] = sized_field(
        rule=HEATING_VALUE_LAW, optional=True
    )
    #: Density of the fuel; no calculation reads it either. Sizable and optional for the
    #: same two reasons as the heating value above.
    fuel_density_in_kg_per_m3: Sizable[Optional[float]] = sized_field(rule=DENSITY_LAW, optional=True)

    @preset
    @classmethod
    def preset_standard(cls, name: str) -> "FuelMeterConfig":
        """The fuel meter of a household, accounting whatever its generator burns.

        The only preset the class has, and it pins nothing: the carrier and the two fuel
        constants stay ``AUTO`` so that :data:`CARRIER_LAW`, :data:`HEATING_VALUE_LAW` and
        :data:`DENSITY_LAW` copy them off the generator. There are deliberately no
        ``oil``/``pellets``/``wood_chips``/``district_heating`` presets: with the three values
        copied there is nothing left for four presets to differ in, and a preset that pinned a
        carrier would be the second statement of a fact the generator already makes.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            FuelMeterConfig: The preset configuration, with all three fuel values unsized.
        """
        return cls(component_id=ComponentID(name=name))


class FuelMeter(DynamicComponent, cp.MeterComponent):
    """Fuel meter class."""

    cost_relevance = CostRelevance.METER

    # Outputs
    HeatConsumption: ClassVar[str] = "HeatConsumption"
    CumulativeConsumption: ClassVar[str] = "CumulativeConsumption"

    #: Stable key of the one channel this meter has: the fuel a participant burned, reported as
    #: energy. Named like the electricity meter's channel of the same role so that a reader who
    #: has seen one aggregator's declaration recognises the other's.
    CONSUMPTION_UNCONTROLLED_CHANNEL: ClassVar[str] = "consumption_uncontrolled"

    #: The one flow this meter understands, declared so that an energy-system file can address a
    #: heat source at it. It is a description of the wiring the setups already build through
    #: :meth:`get_default_connections_from_generic_boiler` and its district-heating twin, and it
    #: repeats their tag, unit and weight exactly rather than inventing a second vocabulary.
    #:
    #: The load type is the wildcard because the carrier of this one flow is not a property of
    #: the meter: a boiler types its energy-demand outputs by fuel, so the same channel sees oil
    #: in one household and wood chips in the next, and a district-heating source feeds it space
    #: heating and hot water — two load types — in a single household. The unit stays strict,
    #: because the sum in :meth:`i_simulate` is in watt-hours whatever the carrier.
    #:
    #: Dispatch is forbidden: a meter measures and never controls, so every participant carries
    #: the reserved monitored-only weight and none of the meter's outputs is a per-participant
    #: signal.
    CHANNELS: Tuple[DynamicConnectionChannel, ...] = (
        DynamicConnectionChannel(
            key=CONSUMPTION_UNCONTROLLED_CHANNEL,
            tags=frozenset({lt.InandOutputType.HEAT_CONSUMPTION}),
            load_type=lt.LoadTypes.ANY,
            unit=lt.Units.WATT_HOUR,
            dispatch=DispatchRule.FORBIDDEN,
        ),
    )

    #: Carriers a feed may bring in beside the configured one, keyed by the configured carrier.
    #: Only district heating needs an entry, and it is not a relaxation but a restatement of what
    #: this class's own :meth:`get_default_connections_from_generic_district_heating` declares: a
    #: district-heating source types its two energy outputs by heat domain — space heating and
    #: hot water — while the meter is configured for the network it is billed by, so the two names
    #: legitimately differ. Every other carrier is metered by a source that types its output as
    #: that carrier, and any other name is exactly the mispricing the carrier check must catch.
    ADDITIONALLY_ACCEPTED_CARRIERS: ClassVar[Dict[lt.LoadTypes, Tuple[lt.LoadTypes, ...]]] = {
        lt.LoadTypes.DISTRICTHEATING: (lt.LoadTypes.HEATING, lt.LoadTypes.WARM_WATER),
    }

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: FuelMeterConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Initialize the component."""
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.config: FuelMeterConfig = config
        self.name: str = self.config.component_id.name
        self.my_component_inputs: List[DynamicConnectionInput] = []
        self.my_component_outputs: List[DynamicConnectionOutput] = []
        self.my_simulation_parameters: SimulationParameters = my_simulation_parameters
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_component_inputs=self.my_component_inputs,
            my_component_outputs=self.my_component_outputs,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        #: The carrier this meter accounts and the heating value and density
        #: of that fuel, read off the configuration once.
        #: All three are sizable, so a law may have filled them in; ``concrete`` is the read
        #: site's statement that they have been resolved by the time a component is built.
        self.fuel_loadtype: lt.LoadTypes = concrete(self.config.fuel_loadtype)
        self.heating_value_of_fuel_in_kwh_per_liter: Optional[float] = concrete(
            self.config.heating_value_of_fuel_in_kwh_per_liter
        )
        self.fuel_density_in_kg_per_m3: Optional[float] = concrete(self.config.fuel_density_in_kg_per_m3)
        # check if component has valid fuel loadtype
        if self.fuel_loadtype not in [
            lt.LoadTypes.OIL,
            lt.LoadTypes.PELLETS,
            lt.LoadTypes.WOOD_CHIPS,
            lt.LoadTypes.DISTRICTHEATING,
        ]:
            raise ValueError(
                f"FuelMeter {self.component_name} has invalid fuel loadtype: {self.fuel_loadtype}. "
                f"Either use {lt.LoadTypes.OIL}, {lt.LoadTypes.PELLETS}, {lt.LoadTypes.WOOD_CHIPS} or {lt.LoadTypes.DISTRICTHEATING} "
                "or add new fuel_type (except gas or electricity, for those there are already meters available)"
            )

        self.production_inputs: List[ComponentInput] = []
        self.consumption_uncontrolled_inputs: List[ComponentInput] = []

        self.seconds_per_timestep: int = self.my_simulation_parameters.seconds_per_timestep
        # Component has states
        self.state: FuelMeterState = FuelMeterState(cumulative_consumption_in_watt_hour=0)
        self.previous_state: FuelMeterState = self.state.self_copy()

        self.heat_consumption_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.HeatConsumption,
            load_type=lt.LoadTypes.HEATING,
            unit=lt.Units.WATT_HOUR,
            output_description=f"here a description for {self.HeatConsumption} will follow.",
        )

        self.cumulative_heat_consumption_channel: cp.ComponentOutput = self.add_output(
            object_name=self.component_name,
            field_name=self.CumulativeConsumption,
            load_type=lt.LoadTypes.HEATING,
            unit=lt.Units.WATT_HOUR,
            output_description=f"here a description for {self.CumulativeConsumption} will follow.",
            aggregation=lt.OutputAggregation.LAST,
        )

        self.add_dynamic_default_connections(self.get_default_connections_from_generic_district_heating())
        self.add_dynamic_default_connections(self.get_default_connections_from_generic_boiler())

    def resolve_dynamic_connections(self, connections: List[ResolvedDynamicConnection]) -> None:
        """Checks the carrier of every feed against this meter's own, then creates the ports.

        The channel this meter declares wildcards the load type, because it is a class-level
        declaration and a class cannot know which fuel the instance in a given household was
        configured for. The instance does know: the cost engine prices and books emissions
        for ``fuel_loadtype`` alone. Nothing between the two would notice a wood-chip feed
        arriving at a meter configured for oil — the numbers would be summed, priced as oil and
        reported without a word — so the mismatch is refused here, where the configured carrier
        and the feed's carrier are both in hand for the first time.

        The check runs over the whole batch before a single port is created, so a file this meter
        refuses leaves the component exactly as it was rather than half grown.

        Args:
            connections: The resolved feeds, already validated against this component's channels
                by the energy-system resolver.

        Raises:
            ValueError: If a feed carries a concrete load type this meter is not configured to
                measure. The resolver turns it into a located energy-system error.
        """
        self._check_feeds_carry_the_configured_fuel(connections)
        super().resolve_dynamic_connections(connections)

    def feed_carrier_mismatches(
        self,
        *,
        source_object_name: str,
        source_component_output: str,
        source_load_type: lt.LoadTypes,
    ) -> Tuple[str, ...]:
        """Return a refusal sentence when ``source_load_type`` disagrees with ``fuel_loadtype``, else ``()``.

        A source typed as ``LoadTypes.ANY`` stays accepted, as do the heat-domain names of
        :attr:`ADDITIONALLY_ACCEPTED_CARRIERS` for a district-heating meter. Any other concrete
        carrier would be summed and priced as ``fuel_loadtype``, so both declarative resolution
        and imperative wiring consult this method to refuse it.

        Args:
            source_object_name: Name of the participant component publishing the feed.
            source_component_output: Field name of the participant's output port.
            source_load_type: Load type carried by the participant's feed.

        Returns:
            A 1-tuple containing the refusal sentence, or an empty tuple when accepted.
        """
        configured = self.fuel_loadtype
        if PortTypeCompatibility.load_types_agree(source_load_type, configured):
            return ()
        if source_load_type in self.ADDITIONALLY_ACCEPTED_CARRIERS.get(configured, ()):
            return ()
        return (
            f"the feed '{source_object_name}.{source_component_output}' carries "
            f"'{source_load_type.name}', but this meter is configured to measure and price "
            f"'{configured.name}' (fuel_loadtype); configure the meter for the carrier it "
            "meters, or feed it the matching source.",
        )

    def _check_feeds_carry_the_configured_fuel(
        self, connections: List[ResolvedDynamicConnection]
    ) -> None:
        """Refuses a feed whose carrier this meter would measure but price as something else.

        Args:
            connections: The resolved feeds to check, in resolution order.

        Raises:
            ValueError: On the first feed whose carrier disagrees with ``fuel_loadtype``,
                naming the participant, its output and both carriers.
        """
        for connection in connections:
            mismatches = self.feed_carrier_mismatches(
                source_object_name=connection.source_name,
                source_component_output=connection.source_output,
                source_load_type=connection.source_port.load_type,
            )
            if mismatches:
                raise ValueError(mismatches[0])

    def get_default_connections_from_generic_district_heating(
        self,
    ) -> List[DynamicComponentConnection]:
        """Get generic district heating default connections."""

        dynamic_connections = []
        heat_source_class_name = "DistrictHeating"
        dynamic_connections.append(
            DynamicComponentConnection(
                source_class_name=heat_source_class_name,
                source_component_field_name="ThermalOutputShEnergy",
                source_load_type=lt.LoadTypes.HEATING,
                source_unit=lt.Units.WATT_HOUR,
                source_tags=[
                    lt.InandOutputType.HEAT_CONSUMPTION,
                ],
                source_weight=999,
            )
        )
        dynamic_connections.append(
            DynamicComponentConnection(
                source_class_name=heat_source_class_name,
                source_component_field_name="ThermalOutputDhwEnergy",
                # DHW heat carries the WARM_WATER energy domain (LoadTypes rule 3),
                # matching the DistrictHeating output declaration; the SH twin above
                # correctly uses HEATING.
                source_load_type=lt.LoadTypes.WARM_WATER,
                source_unit=lt.Units.WATT_HOUR,
                source_tags=[
                    lt.InandOutputType.HEAT_CONSUMPTION,
                ],
                source_weight=999,
            )
        )
        return dynamic_connections

    def get_default_connections_from_generic_boiler(
        self,
    ) -> List[DynamicComponentConnection]:
        """Get generic district boiler default connections."""

        dynamic_connections = []
        heat_source_class_name = "GenericBoiler"
        dynamic_connections.append(
            DynamicComponentConnection(
                source_class_name=heat_source_class_name,
                source_component_field_name="EnergyDemandSh",
                # The boiler types its energy-demand outputs by fuel carrier (oil,
                # pellets, wood chips, ...); the fuel meter accepts any of them.
                source_load_type=lt.LoadTypes.ANY,
                source_unit=lt.Units.WATT_HOUR,
                source_tags=[
                    lt.InandOutputType.HEAT_CONSUMPTION,
                ],
                source_weight=999,
            )
        )
        dynamic_connections.append(
            DynamicComponentConnection(
                source_class_name=heat_source_class_name,
                source_component_field_name="EnergyDemandDhw",
                source_load_type=lt.LoadTypes.ANY,
                source_unit=lt.Units.WATT_HOUR,
                source_tags=[
                    lt.InandOutputType.HEAT_CONSUMPTION,
                ],
                source_weight=999,
            )
        )
        return dynamic_connections

    def metered_exchanges(self) -> Tuple[MeteredExchange, ...]:
        """The fuel this meter publishes as bought, in Wh: oil, pellets, wood chips or district heat (spec §4.4).

        The energy balance draws the meter between the fuel's supply node and the devices whose fuel ports it reads,
        and checks per step that ``HeatConsumption``, the energy of the fuel it counts, equals what they take.

        Returns:
            The one exchange of the configured fuel.
        """
        return (MeteredExchange(EnergyPort.carrier_of_fuel(self.fuel_loadtype), self.HeatConsumption),)

    def write_to_report(self) -> List[str]:
        """Writes relevant information to report."""
        return self.config.get_string_dict()

    def i_save_state(self) -> None:
        """Saves the state."""
        self.previous_state = self.state.self_copy()

    def i_restore_state(self) -> None:
        """Restores the state."""
        self.state = self.previous_state.self_copy()

    def i_prepare_simulation(self) -> None:
        """Prepares the simulation."""
        pass

    def i_doublecheck(self, timestep: int, stsv: cp.SingleTimeStepValues) -> None:
        """Doublechecks values."""
        pass

    def i_simulate(self, timestep: int, stsv: cp.SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulate the fuel meter for a single time step.

        Sums all heat-consumption inputs, writes the per-step and cumulative
        consumption to outputs, and updates the internal state.

        Args:
            timestep: Current simulation timestep index.
            stsv: Single-time-step values object for reading inputs / writing outputs.
            force_convergence: Whether convergence should be forced.
        """

        if timestep == 0:
            self.consumption_uncontrolled_inputs = self.get_channel_inputs(self.CONSUMPTION_UNCONTROLLED_CHANNEL)

        # get sum of consumptions of all inputs
        consumption_uncontrolled_in_watt_hour = sum(
            [stsv.get_input_value(component_input=elem) for elem in self.consumption_uncontrolled_inputs]
        )

        # calculate cumulative consumption
        cumulative_consumption_in_watt_hour = (
            self.state.cumulative_consumption_in_watt_hour + consumption_uncontrolled_in_watt_hour
        )

        # set outputs

        stsv.set_output_value(
            self.heat_consumption_channel,
            consumption_uncontrolled_in_watt_hour,
        )
        stsv.set_output_value(
            self.cumulative_heat_consumption_channel,
            cumulative_consumption_in_watt_hour,
        )
        self.state.cumulative_consumption_in_watt_hour = cumulative_consumption_in_watt_hour

    def get_component_kpi_entries(
        self,
        all_outputs: List[cp.ComponentOutput],
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the respective component and return all KPI entries as list."""
        total_heat_consumed_in_kwh: Optional[float] = None
        for index, output in enumerate(all_outputs):
            if (
                output.component_name == self.component_name
                and output.field_name == self.HeatConsumption
                and output.unit == lt.Units.WATT_HOUR
            ):
                total_heat_consumed_in_kwh = sum(postprocessing_results.iloc[:, index]) * 1e-3
                break
        assert total_heat_consumed_in_kwh is not None

        energy_consumption = KpiEntry(
            name="Total energy consumption",
            unit="kWh",
            value=round(total_heat_consumed_in_kwh, 2),
            tag=KpiTagEnumClass.FUEL_METER,
            description=self.component_name,
        )
        return [energy_consumption]


@dataclass
class FuelMeterState:
    """FuelMeterState class."""

    cumulative_consumption_in_watt_hour: float

    def self_copy(
        self,
    ) -> "FuelMeterState":
        """Create a copy of this FuelMeterState.

        Returns:
            A new FuelMeterState with the same cumulative consumption.
        """
        return FuelMeterState(
            self.cumulative_consumption_in_watt_hour,
        )
