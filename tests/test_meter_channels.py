"""The three meters' channel declarations, and the wildcard that makes them work.

An aggregator's ``CHANNELS`` tuple is the energy-system file format's contract for that
component: it is what an author's feed is matched against, and it is the only thing standing
between a written feed and an input the aggregator will sum for a whole simulated year. The fuel
and gas meters declare theirs with a wildcard load type, because the carrier of the flow they
measure is a property of the household rather than of the meter, and that relaxation is precisely
where a wrong unit or a mis-priced carrier could slip through unnoticed.

Both halves are pinned here. The first half is the port-type predicate itself — one class now,
shared by the channel matcher and the port-to-port wire checks — asserted directly on the three
meters' declarations. The second half is the carrier cross-check the fuel and gas meters run over
the feeds a file hands them, which is the instance-level answer to a class-level channel that
cannot know which fuel the meter was configured to price.

The matcher and resolver tests drive :class:`ChannelMatcher` and
:class:`DynamicConnectionResolver` directly rather than through a document, the same route the
signal-collision tests of ``test_energy_system_dispatch`` take, because the arrangements they
provoke need a participant no shipped energy-system file wires yet.
"""

from dataclasses import dataclass, replace
from functools import partial
from typing import Callable, ClassVar, List, Optional, Tuple

import pytest
from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import Component, ComponentOutput, SingleTimeStepValues
from hisim.component_wrapper import ComponentWrapper
from hisim.components.fuel_meter import FuelMeter, FuelMeterConfig
from hisim.components.gas_meter import GasMeter, GasMeterConfig
from hisim.components.heating_meter import HeatingMeter, HeatingMeterConfig
from hisim.config import ComponentID, ConfigBase, DisplayConfig, SizingContext
from hisim.config.channels import DispatchRule, DynamicConnectionChannel, PortTypeCompatibility
from hisim.dynamic_component import DynamicComponent, DynamicComponentConnection, UnfitComponentFeedError
from hisim.energy_system.channel_matching import ChannelMatcher
from hisim.energy_system.channels import FeedRequest
from hisim.energy_system.errors import EnergySystemWiringError, WiringRefusal
from hisim.energy_system.feed_resolution import DynamicConnectionResolver
from hisim.simulationparameters import SimulationParameters
from tests.functions_for_testing import WiringRules


@dataclass_json
@dataclass
class HeatSourceStubConfig(ConfigBase):
    """Configuration of the one-output heat source the meter-channel tests feed into a meter.

    It carries the identity, the carrier and the physical unit its single output is typed with,
    because the carrier and unit cross-checks are what these tests vary: the whole point of the
    arrangement is to hand a meter a feed whose load type or unit does or does not match what the
    meter's channel and configuration accept.
    """

    @classmethod
    def get_main_classname(cls) -> str:
        """Returns the full class name of the base class."""
        return HeatSourceStub.get_full_classname()

    component_id: ComponentID
    carrier: lt.LoadTypes
    unit: lt.Units = lt.Units.WATT_HOUR


class HeatSourceStub(Component):
    """A heat source with one output, typed with whatever carrier and unit the test asks for.

    A real boiler would do here, but only at the price of a controller, a storage and a building
    to size it against, and none of that is what is under test. This stub publishes one port in
    the carrier and unit the test chooses — defaulting to watt-hours for carrier cross-checks, or
    another unit such as watts or kg/s for unit cross-checks.

    It models no device, so a setup built from it can still be asked for costs; nothing here ever
    runs a timestep, but the lifecycle methods are implemented because the base class requires
    them.
    """

    #: A generator with nothing to buy and nothing to run; see ``Component.MODELS_NO_DEVICE``.
    MODELS_NO_DEVICE: ClassVar[bool] = True

    #: The one output, named after the energy-demand outputs a real boiler publishes.
    EnergyDemand: ClassVar[str] = "EnergyDemand"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: HeatSourceStubConfig,
        my_display_config: Optional[DisplayConfig] = None,
    ) -> None:
        """Builds the stub and publishes its single output.

        Args:
            my_simulation_parameters: Simulation parameters of the run.
            config: Identity, carrier and unit the output is typed with.
            my_display_config: Display configuration; a default one is made when omitted.
        """
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.config: HeatSourceStubConfig = config
        self.my_simulation_parameters: SimulationParameters = my_simulation_parameters
        super().__init__(
            name=self.get_component_name(),
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        self.energy_demand_channel: ComponentOutput = self.add_output(
            self.component_name,
            self.EnergyDemand,
            config.carrier,
            config.unit,
            output_description="The energy this source consumed, typed by its carrier.",
        )

    def i_save_state(self) -> None:
        """Saves the state; the stub has none."""

    def i_restore_state(self) -> None:
        """Restores the state; the stub has none."""

    def i_prepare_simulation(self) -> None:
        """Prepares the simulation; nothing to prepare."""

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublechecks the timestep; nothing to check."""

    def i_simulate(
        self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool
    ) -> None:
        """Writes a constant so the port has a value; no test ever runs a timestep."""
        stsv.set_output_value(self.energy_demand_channel, 0.0)

    def write_to_report(self) -> List[str]:
        """Writes the configuration to the report.

        Returns:
            One formatted line per configuration field.
        """
        return self.config.get_string_dict()


class MeterFixtures:
    """Builds the meters, the sources and the feeds the tests below vary one field at a time.

    Every arrangement here is the same shape — one heat source, one meter, one monitored-only
    feed carrying the meter's own flow tag — so that each test differs from the next in exactly
    the value it is about: the source's carrier, the source's unit, or the meter's configured
    fuel. Sharing the construction keeps the tests about the rule rather than about the fixture.
    """

    #: Weight every feed here carries. A meter's channels forbid dispatch, so its participants
    #: must use the reserved monitored-only weight.
    MONITORED_ONLY: ClassVar[int] = FeedRequest.MONITORED_ONLY_WEIGHT

    #: Name the meter is registered under in the resolver's index and named by in messages.
    METER_NAME: ClassVar[str] = "meter"

    #: Name the heat source is registered under.
    SOURCE_NAME: ClassVar[str] = "heat_source"

    @classmethod
    def parameters(cls) -> SimulationParameters:
        """Builds the shortest simulation the components will accept.

        Returns:
            One day at a quarter-hour resolution.
        """
        return SimulationParameters.one_day_only(2021, 900)

    @classmethod
    def fuel_meter(cls, fuel: lt.LoadTypes = lt.LoadTypes.OIL) -> FuelMeter:
        """Builds a fuel meter configured for one carrier.

        Args:
            fuel: The carrier the meter measures and prices.

        Returns:
            The meter.
        """
        return FuelMeter(
            my_simulation_parameters=cls.parameters(),
            config=FuelMeterConfig.preset_standard(cls.METER_NAME).resolve(
                SizingContext(
                    energy_carrier=fuel,
                    # The channel tests never price anything, so the two constants only have to
                    # be resolved; oil's are used for every carrier.
                    heating_value_of_fuel_in_kwh_per_liter=9.821666666666667,
                    fuel_density_in_kg_per_m3=830.0,
                )
            ),
        )

    @classmethod
    def gas_meter(cls, gas: lt.LoadTypes = lt.LoadTypes.GAS) -> GasMeter:
        """Builds a gas meter configured for one carrier.

        Args:
            gas: The gas the meter measures and prices.

        Returns:
            The meter.
        """
        return GasMeter(
            my_simulation_parameters=cls.parameters(),
            config=GasMeterConfig.preset_standard(cls.METER_NAME).resolve(
                SizingContext(energy_carrier=gas)
            ),
        )

    @classmethod
    def heating_meter(cls) -> HeatingMeter:
        """Builds a heating meter with concrete HEATING / WATT channels.

        Returns:
            The meter.
        """
        return HeatingMeter(
            my_simulation_parameters=cls.parameters(),
            config=HeatingMeterConfig.preset_standard(cls.METER_NAME),
        )

    @classmethod
    def heat_source(cls, carrier: lt.LoadTypes, unit: lt.Units = lt.Units.WATT_HOUR) -> HeatSourceStub:
        """Builds the stub source with its output typed by one carrier and unit.

        Args:
            carrier: Load type of the stub's single output.
            unit: Physical unit of the stub's single output, defaulting to watt-hours.

        Returns:
            The source.
        """
        return HeatSourceStub(
            my_simulation_parameters=cls.parameters(),
            config=HeatSourceStubConfig(
                component_id=ComponentID(name=cls.SOURCE_NAME), carrier=carrier, unit=unit
            ),
        )

    @classmethod
    def feed(cls, flow_tag: lt.InandOutputType) -> FeedRequest:
        """Builds the monitored-only feed that addresses the stub's output at the meter.

        Args:
            flow_tag: The flow tag selecting the meter's channel.

        Returns:
            The feed request.
        """
        return FeedRequest(
            consumer=cls.METER_NAME,
            source=cls.SOURCE_NAME,
            output=HeatSourceStub.EnergyDemand,
            component_type=None,
            flow_tags=(flow_tag,),
            weight=cls.MONITORED_ONLY,
        )

    @classmethod
    def resolve(
        cls, meter: Component, source: HeatSourceStub, flow_tag: lt.InandOutputType
    ) -> None:
        """Drives the resolver over the one feed from the source into the meter.

        Args:
            meter: The aggregating meter the feed is addressed at.
            source: The participant the feed measures.
            flow_tag: The flow tag selecting the meter's channel.

        Raises:
            EnergySystemWiringError: Whatever the resolver decides about the arrangement.
        """
        resolver = DynamicConnectionResolver({cls.SOURCE_NAME: source, cls.METER_NAME: meter})
        resolver.resolve_target(cls.METER_NAME, [cls.feed(flow_tag)])
        WiringRules.refuse(resolver.refusals)


@pytest.mark.base
def test_the_wildcard_agrees_with_everything_on_both_sides() -> None:
    """The port-type predicate is symmetric, which is what makes one class serve two callers.

    A wire and a feed ask the same question from opposite sides — a port against a port, a port
    against a channel — so an asymmetric answer would let a connection be legal by hand and
    refused as a feed. Two differing concrete values stay the mismatch the predicate exists for.
    """
    assert PortTypeCompatibility.load_types_agree(lt.LoadTypes.ANY, lt.LoadTypes.HEATING)
    assert PortTypeCompatibility.load_types_agree(lt.LoadTypes.HEATING, lt.LoadTypes.ANY)
    assert PortTypeCompatibility.load_types_agree(lt.LoadTypes.OIL, lt.LoadTypes.OIL)
    assert not PortTypeCompatibility.load_types_agree(lt.LoadTypes.OIL, lt.LoadTypes.HEATING)

    assert PortTypeCompatibility.units_agree(lt.Units.ANY, lt.Units.WATT_HOUR)
    assert PortTypeCompatibility.units_agree(lt.Units.WATT_HOUR, lt.Units.ANY)
    assert not PortTypeCompatibility.units_agree(lt.Units.WATT, lt.Units.WATT_HOUR)


@pytest.mark.base
def test_the_fuel_meter_channel_takes_any_carrier_but_only_watt_hours() -> None:
    """The fuel meter's declaration is loose about the carrier and strict about the unit.

    Which fuel arrives depends on the household — a boiler types its energy-demand outputs by
    carrier — so the channel cannot name one. The unit is the half that never varies: the sum in
    ``i_simulate`` is in watt-hours whatever burns, and a power output landing in it would be
    added to energies without a word.
    """
    channel = FuelMeter.get_channel(FuelMeter.CONSUMPTION_UNCONTROLLED_CHANNEL)

    assert channel.accepts_load_type(lt.LoadTypes.OIL)
    assert channel.accepts_load_type(lt.LoadTypes.WOOD_CHIPS)
    assert channel.accepts_unit(lt.Units.WATT_HOUR)
    assert not channel.accepts_unit(lt.Units.WATT)


@pytest.mark.base
def test_the_heating_meter_channel_is_concrete_but_still_takes_a_generic_signal() -> None:
    """A concrete channel refuses a different concrete carrier and accepts the wildcard.

    Everything the heating meter measures is heat, so its channels name it and catch a
    temperature summed into a power balance. The wildcard on the *source* side is a separate
    matter: it is HiSim's idiom for a port with no physical type of its own, and a hand-written
    wire from such a port into a heating input is already legal, so the channel path must permit
    exactly the same thing.
    """
    channel = HeatingMeter.get_channel(HeatingMeter.CONSUMPTION_UNCONTROLLED_CHANNEL)

    assert channel.accepts_load_type(lt.LoadTypes.HEATING)
    assert not channel.accepts_load_type(lt.LoadTypes.OIL)
    assert channel.accepts_load_type(lt.LoadTypes.ANY)


@pytest.mark.base
def test_the_matcher_lets_any_carrier_reach_the_fuel_and_gas_meters() -> None:
    """A feed with the right tag and unit matches whatever carrier its port happens to name.

    This is the declaration doing its job through the matcher rather than through the predicate:
    the wood chips of one household and the green hydrogen of another reach the same channel that
    natural gas and oil do, because the tag and the unit are what identify the flow.
    """
    refusals: List[WiringRefusal] = []
    fuel_channel = ChannelMatcher.match_and_validate(
        feed=MeterFixtures.feed(lt.InandOutputType.HEAT_CONSUMPTION),
        channels=FuelMeter.CHANNELS,
        target="the fuel meter",
        refusals=refusals,
        source_load_type=lt.LoadTypes.WOOD_CHIPS,
        source_unit=lt.Units.WATT_HOUR,
    )
    assert fuel_channel is not None and fuel_channel.key == FuelMeter.CONSUMPTION_UNCONTROLLED_CHANNEL

    gas_channel = ChannelMatcher.match_and_validate(
        feed=MeterFixtures.feed(lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED),
        channels=GasMeter.CHANNELS,
        target="the gas meter",
        refusals=refusals,
        source_load_type=lt.LoadTypes.GREEN_HYDROGEN,
        source_unit=lt.Units.WATT_HOUR,
    )
    assert gas_channel is not None and gas_channel.key == GasMeter.CONSUMPTION_UNCONTROLLED_CHANNEL
    assert not refusals


@pytest.mark.base
def test_a_mass_flow_feed_selects_the_gas_meter_s_mass_flow_channel_and_only_in_kg_per_s() -> None:
    """A feed tagged ``MASS_FLOW`` beside the consumption tag reaches the kg/s channel; one in Wh is refused there.

    A CHP publishes the hydrogen it burns as a mass flow, which the gas meter converts by the gas's heating value, so
    the feed must land on the channel that converts it and nowhere else. Catches the two consumption channels tying
    (overlapping instead of nested tag sets) and a mass-flow channel that would sum watt-hours unconverted.
    """
    feed = replace(
        MeterFixtures.feed(lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED),
        flow_tags=(lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED, lt.InandOutputType.MASS_FLOW),
    )
    refusals: List[WiringRefusal] = []
    channel = ChannelMatcher.match_and_validate(
        feed=feed,
        channels=GasMeter.CHANNELS,
        target="the gas meter",
        refusals=refusals,
        source_load_type=lt.LoadTypes.GREEN_HYDROGEN,
        source_unit=lt.Units.KG_PER_SEC,
    )
    assert channel is not None and channel.key == GasMeter.CONSUMPTION_MASS_FLOW_CHANNEL and not refusals
    with pytest.raises(EnergySystemWiringError) as caught:
        ChannelMatcher.match_and_validate(
            feed=feed,
            channels=GasMeter.CHANNELS,
            target="the gas meter",
            refusals=refusals,
            source_load_type=lt.LoadTypes.GREEN_HYDROGEN,
            source_unit=lt.Units.WATT_HOUR,
        )
        WiringRules.refuse(refusals)
    assert caught.value.error_id.value == "EF-30"


@pytest.mark.base
def test_the_matcher_refuses_a_feed_in_the_wrong_unit() -> None:
    """The unit the wildcard does not cover is still checked, and refused with ``EF-30``.

    Wildcarding the carrier must not be read as wildcarding the port description, which is the
    mistake this test exists to catch: a power output feeding an energy channel is the classic
    way to end up with a plausible-looking total that means nothing.
    """
    refusals: List[WiringRefusal] = []
    with pytest.raises(EnergySystemWiringError) as caught:
        ChannelMatcher.match_and_validate(
            feed=MeterFixtures.feed(lt.InandOutputType.HEAT_CONSUMPTION),
            channels=FuelMeter.CHANNELS,
            target="the fuel meter",
            refusals=refusals,
            source_load_type=lt.LoadTypes.OIL,
            source_unit=lt.Units.WATT,
        )
        WiringRules.refuse(refusals)

    assert caught.value.error_id.value == "EF-30"


@pytest.mark.base
def test_a_carrier_the_fuel_meter_does_not_price_is_refused_at_the_resolver() -> None:
    """Wood chips fed into an oil meter are refused, naming both carriers.

    The channel is a class-level declaration and therefore cannot know which fuel this instance
    was configured for, while the cost engine prices everything the instance measures as that
    one fuel. Without this check the wood chips would be summed, billed at the oil price, given
    the oil emission factor and reported as a perfectly ordinary result. The refusal reaches the
    author as an ordinary located wiring error, because the resolver translates it.
    """
    with pytest.raises(EnergySystemWiringError) as caught:
        MeterFixtures.resolve(
            MeterFixtures.fuel_meter(lt.LoadTypes.OIL),
            MeterFixtures.heat_source(lt.LoadTypes.WOOD_CHIPS),
            lt.InandOutputType.HEAT_CONSUMPTION,
        )

    assert caught.value.error_id.value == "EF-30"
    assert "WOOD_CHIPS" in str(caught.value)
    assert "OIL" in str(caught.value)


@pytest.mark.base
def test_the_configured_carrier_resolves_at_the_fuel_meter() -> None:
    """The arrangement the cross-check is meant to let through does go through.

    Same meter, same feed, same tag: only the source's carrier differs from the refused case, so
    a failure here would mean the check is refusing the very wiring the meter exists for.
    """
    MeterFixtures.resolve(
        MeterFixtures.fuel_meter(lt.LoadTypes.OIL),
        MeterFixtures.heat_source(lt.LoadTypes.OIL),
        lt.InandOutputType.HEAT_CONSUMPTION,
    )


@pytest.mark.base
def test_a_generically_typed_source_resolves_at_the_fuel_meter() -> None:
    """A source that names no carrier of its own is accepted, which is what the wildcard is for.

    A component may legitimately publish an energy output with no physical load type — the
    meter's configuration is then the only statement about what is flowing — and refusing that
    would make the wildcard unusable on the very path it was introduced for.
    """
    MeterFixtures.resolve(
        MeterFixtures.fuel_meter(lt.LoadTypes.OIL),
        MeterFixtures.heat_source(lt.LoadTypes.ANY),
        lt.InandOutputType.HEAT_CONSUMPTION,
    )


@pytest.mark.base
def test_a_gas_the_meter_does_not_price_is_refused_at_the_resolver() -> None:
    """Green hydrogen fed into a natural-gas meter is refused, naming both carriers.

    The gas meter has the same footgun as the fuel meter and the same reason for it: two channels
    wildcarding the load type, one ``gas_loadtype`` deciding the price and the emission factor of
    everything they sum.
    """
    with pytest.raises(EnergySystemWiringError) as caught:
        MeterFixtures.resolve(
            MeterFixtures.gas_meter(lt.LoadTypes.GAS),
            MeterFixtures.heat_source(lt.LoadTypes.GREEN_HYDROGEN),
            lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED,
        )

    assert caught.value.error_id.value == "EF-30"
    assert "GREEN_HYDROGEN" in str(caught.value)
    assert "GAS" in str(caught.value)


@pytest.mark.base
def test_the_configured_gas_resolves_at_the_gas_meter() -> None:
    """The matching gas goes through, so the check refuses mismatches and nothing else."""
    MeterFixtures.resolve(
        MeterFixtures.gas_meter(lt.LoadTypes.GAS),
        MeterFixtures.heat_source(lt.LoadTypes.GAS),
        lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED,
    )


@pytest.mark.base
def test_a_district_heating_meter_takes_the_heat_domain_carriers_its_own_defaults_declare() -> None:
    """The one sanctioned carrier widening — district heating's two heat domains — stays open.

    A district-heating source types its two energy outputs by heat domain, space heating and hot
    water, while the meter is configured for the network it is billed by; the meter's own default
    connections have always declared exactly that pairing. The carrier cross-check consults
    :attr:`FuelMeter.ADDITIONALLY_ACCEPTED_CARRIERS` to keep it working, and this test pins that
    the table really covers both domains — and nothing else, so an oil feed still cannot reach a
    district-heating bill.
    """
    for carrier in (lt.LoadTypes.HEATING, lt.LoadTypes.WARM_WATER):
        MeterFixtures.resolve(
            MeterFixtures.fuel_meter(lt.LoadTypes.DISTRICTHEATING),
            MeterFixtures.heat_source(carrier),
            lt.InandOutputType.HEAT_CONSUMPTION,
        )

    with pytest.raises(EnergySystemWiringError) as caught:
        MeterFixtures.resolve(
            MeterFixtures.fuel_meter(lt.LoadTypes.DISTRICTHEATING),
            MeterFixtures.heat_source(lt.LoadTypes.OIL),
            lt.InandOutputType.HEAT_CONSUMPTION,
        )
    assert caught.value.error_id.value == "EF-30"
    assert "DISTRICTHEATING" in str(caught.value)


@pytest.mark.base
def test_both_build_paths_hand_the_meter_its_participants_in_one_summation_order() -> None:
    """Catches the two build paths disagreeing about the order an aggregator sums participants in.

    The path-independence of the summation (F-35) does not come from each path sorting for
    itself: it comes from both paths keying on the same strings. The runtime component name the
    wiring stage records on a resolved port must be the very name a Python setup passes to
    ``add_component_input_and_connect``, and the resolved connection's output must be the field
    name the add-API stores. Nothing else asserts that cross-path invariant, so this test builds
    the same two-participant arrangement once through each path and requires
    ``get_dynamic_inputs`` to hand back the identical sequence. The participants share one weight
    and are created zebra-first, so a path that fell back to creation order, or keyed on a
    different string, fails the comparison rather than passing by accident.
    """
    zebra = "zebra_boiler"
    alpha = "alpha_boiler"

    imperative_meter = MeterFixtures.fuel_meter(lt.LoadTypes.OIL)
    for source_name in (zebra, alpha):
        imperative_meter.add_component_input_and_connect(
            source_component_output=HeatSourceStub.EnergyDemand,
            source_object_name=source_name,
            source_load_type=lt.LoadTypes.OIL,
            source_unit=lt.Units.WATT_HOUR,
            source_tags=[lt.InandOutputType.HEAT_CONSUMPTION],
            source_weight=MeterFixtures.MONITORED_ONLY,
        )

    declarative_meter = MeterFixtures.fuel_meter(lt.LoadTypes.OIL)
    sources = {
        name: HeatSourceStub(
            my_simulation_parameters=MeterFixtures.parameters(),
            config=HeatSourceStubConfig(component_id=ComponentID(name=name), carrier=lt.LoadTypes.OIL),
        )
        for name in (zebra, alpha)
    }
    resolver = DynamicConnectionResolver({**sources, MeterFixtures.METER_NAME: declarative_meter})
    resolved = resolver.resolve_target(
        MeterFixtures.METER_NAME,
        [
            FeedRequest(
                consumer=MeterFixtures.METER_NAME,
                source=source_name,
                output=HeatSourceStub.EnergyDemand,
                component_type=None,
                flow_tags=(lt.InandOutputType.HEAT_CONSUMPTION,),
                weight=MeterFixtures.MONITORED_ONLY,
            )
            for source_name in (zebra, alpha)
        ],
    )
    # The wiring stage's one mutating step, replayed verbatim: the resolved port learns the
    # source's runtime component name, which is what the summation key reads at simulation time.
    for connection in resolved:
        declarative_meter.connect_input(
            input_fieldname=connection.aggregator_input_name,
            src_object_name=sources[connection.source_name].component_name,
            src_field_name=connection.source_output,
        )

    def summation_order(meter: FuelMeter) -> List[Tuple[str, str]]:
        """The (source component, source output) sequence the meter would sum, in order.

        Read through ``get_dynamic_inputs`` exactly as the meter's own ``i_simulate`` reads it,
        so the assertion below compares what a run would actually add up.

        Args:
            meter: The aggregating meter, built through either path.

        Returns:
            The ordered source pairs of the meter's consumption participants.
        """
        return [
            (port.src_object_name or "", port.src_field_name or "")
            for port in meter.get_dynamic_inputs(tags=[lt.InandOutputType.HEAT_CONSUMPTION])
        ]

    assert summation_order(imperative_meter) == summation_order(declarative_meter)
    assert summation_order(imperative_meter) == [
        (alpha, HeatSourceStub.EnergyDemand),
        (zebra, HeatSourceStub.EnergyDemand),
    ]


@pytest.mark.base
def test_most_specific_matches_selects_widest_subset_and_surfaces_ties() -> None:
    """Directly exercises the shared channel-selection helper for no-match, nested-winner and tie cases."""
    narrow = DynamicConnectionChannel(
        key="narrow",
        tags=frozenset({lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED}),
        load_type=lt.LoadTypes.ANY,
        unit=lt.Units.WATT_HOUR,
        dispatch=DispatchRule.FORBIDDEN,
    )
    wide = DynamicConnectionChannel(
        key="wide",
        tags=frozenset({lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED, lt.InandOutputType.MASS_FLOW}),
        load_type=lt.LoadTypes.ANY,
        unit=lt.Units.KG_PER_SEC,
        dispatch=DispatchRule.FORBIDDEN,
    )
    overlap_a = DynamicConnectionChannel(
        key="overlap_a",
        tags=frozenset({lt.InandOutputType.HEAT_CONSUMPTION, lt.ComponentType.BOILER}),
        load_type=lt.LoadTypes.HEATING,
        unit=lt.Units.WATT,
        dispatch=DispatchRule.FORBIDDEN,
    )
    overlap_b = DynamicConnectionChannel(
        key="overlap_b",
        tags=frozenset({lt.InandOutputType.HEAT_CONSUMPTION, lt.InandOutputType.MASS_FLOW}),
        load_type=lt.LoadTypes.HEATING,
        unit=lt.Units.WATT,
        dispatch=DispatchRule.FORBIDDEN,
    )

    assert not DynamicConnectionChannel.most_specific_matches((narrow, wide), [lt.InandOutputType.HEAT_CONSUMPTION])
    assert DynamicConnectionChannel.most_specific_matches(
        (narrow, wide), [lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED]
    ) == (narrow,)
    assert DynamicConnectionChannel.most_specific_matches(
        (narrow, wide), [lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED, lt.InandOutputType.MASS_FLOW]
    ) == (wide,)
    assert DynamicConnectionChannel.most_specific_matches(
        (overlap_a, overlap_b),
        [lt.InandOutputType.HEAT_CONSUMPTION, lt.ComponentType.BOILER, lt.InandOutputType.MASS_FLOW],
    ) == (overlap_a, overlap_b)


@pytest.mark.base
def test_the_wirings_of_several_feeds_refuse_an_unfit_one_before_they_wire_any() -> None:
    """Catches a list or a group of sources of which one is refused while the ones before it are already wired.

    Covers both halves of the check: an unfit measured output when the caller states ``ANY``/``Wh`` (as a boiler's
    default connection does), and an unfit caller-stated type or unit when the measured output itself fits or is
    ``ANY``.
    """
    meter = MeterFixtures.fuel_meter(lt.LoadTypes.OIL)
    fitting = MeterFixtures.heat_source(lt.LoadTypes.OIL)
    cases = (
        (MeterFixtures.heat_source(lt.LoadTypes.WOOD_CHIPS), lt.LoadTypes.ANY, lt.Units.WATT_HOUR, "EF-30: .*WOOD_CHIPS.*OIL"),
        (MeterFixtures.heat_source(lt.LoadTypes.OIL, unit=lt.Units.WATT), lt.LoadTypes.ANY, lt.Units.WATT_HOUR, "EF-30: .*'W'.*'Wh'"),
        (MeterFixtures.heat_source(lt.LoadTypes.ANY, unit=lt.Units.ANY), lt.LoadTypes.OIL, lt.Units.WATT, "EF-30: .*'W'.*'Wh'"),
        (MeterFixtures.heat_source(lt.LoadTypes.OIL, unit=lt.Units.WATT_HOUR), lt.LoadTypes.WOOD_CHIPS, lt.Units.WATT_HOUR, "EF-30: .*WOOD_CHIPS.*OIL"),
    )
    for unfit, stated_carrier, stated_unit, refused in cases:
        unfit.component_name = "Unfit"
        with pytest.raises(UnfitComponentFeedError, match=refused):
            meter.add_component_inputs_and_connect(
                source_component_classes=[fitting, unfit],
                source_component_field_name=HeatSourceStub.EnergyDemand,
                source_load_type=stated_carrier,
                source_unit=stated_unit,
                source_tags=[lt.InandOutputType.HEAT_CONSUMPTION],
                source_weight=MeterFixtures.MONITORED_ONLY,
            )
        assert not meter.inputs and not meter.my_component_inputs
        with pytest.raises(UnfitComponentFeedError, match=refused):
            meter.connect_with_dynamic_connections_list(
                [
                    DynamicComponentConnection(
                        source_class_name="HeatSourceStub",
                        source_component_field_name=HeatSourceStub.EnergyDemand,
                        source_load_type=stated_carrier,
                        source_unit=stated_unit,
                        source_tags=[lt.InandOutputType.HEAT_CONSUMPTION],
                        source_weight=MeterFixtures.MONITORED_ONLY,
                        source_instance_name=source.component_name,
                        source_component_instance=source,
                    )
                    for source in (fitting, unfit)
                ]
            )
        assert not meter.inputs and not meter.my_component_inputs


@pytest.mark.base
def test_connect_inputs_refuses_an_unfit_actual_output_behind_a_wildcard_or_misstated_feed() -> None:
    """Catches an imperative feed whose caller-stated wildcard or wrong type hides an unfit actual source output.

    ``add_component_input_and_connect`` and a hand-built ``DynamicComponentConnection`` without an attached source
    component only see the caller-stated metadata at wiring time; once ``ComponentWrapper.connect_inputs`` binds
    ``source_output``, the actual output's carrier and unit are checked against the channel before step 0.
    """
    wood_chips_source = MeterFixtures.heat_source(lt.LoadTypes.WOOD_CHIPS, unit=lt.Units.WATT_HOUR)
    watt_source = MeterFixtures.heat_source(lt.LoadTypes.OIL, unit=lt.Units.WATT)

    for source, stated_carrier, stated_unit, refused in (
        (wood_chips_source, lt.LoadTypes.ANY, lt.Units.WATT_HOUR, "EF-30: .*WOOD_CHIPS.*OIL"),
        (watt_source, lt.LoadTypes.OIL, lt.Units.WATT_HOUR, "EF-30: .*'W'.*'Wh'"),
        (watt_source, lt.LoadTypes.OIL, lt.Units.ANY, "EF-30: .*'W'.*'Wh'"),
    ):
        meter = MeterFixtures.fuel_meter(lt.LoadTypes.OIL)
        meter.add_component_input_and_connect(
            source_object_name=source.component_name,
            source_component_output=HeatSourceStub.EnergyDemand,
            source_load_type=stated_carrier,
            source_unit=stated_unit,
            source_tags=[lt.InandOutputType.HEAT_CONSUMPTION],
            source_weight=MeterFixtures.MONITORED_ONLY,
        )
        wrapper = ComponentWrapper(meter, is_cachable=False, connect_automatically=False)
        with pytest.raises(UnfitComponentFeedError, match=refused):
            wrapper.connect_inputs(list(source.outputs))

    hand_built_meter = MeterFixtures.fuel_meter(lt.LoadTypes.OIL)
    hand_built_meter.connect_with_dynamic_connections_list(
        [
            DynamicComponentConnection(
                source_class_name="HeatSourceStub",
                source_component_field_name=HeatSourceStub.EnergyDemand,
                source_load_type=lt.LoadTypes.ANY,
                source_unit=lt.Units.WATT_HOUR,
                source_tags=[lt.InandOutputType.HEAT_CONSUMPTION],
                source_weight=MeterFixtures.MONITORED_ONLY,
                source_instance_name=wood_chips_source.component_name,
            )
        ]
    )
    wrapper = ComponentWrapper(hand_built_meter, is_cachable=False, connect_automatically=False)
    with pytest.raises(UnfitComponentFeedError, match="EF-30: .*WOOD_CHIPS.*OIL"):
        wrapper.connect_inputs(list(wood_chips_source.outputs))


@pytest.mark.base
def test_connect_with_dynamic_connections_list_skips_absent_optional_port_before_validating() -> None:
    """Catches an absent ``allow_unconnected_mandatory`` port aborting wiring instead of being skipped."""
    meter = MeterFixtures.fuel_meter(lt.LoadTypes.OIL)
    source = MeterFixtures.heat_source(lt.LoadTypes.OIL)
    meter.connect_with_dynamic_connections_list(
        [
            DynamicComponentConnection(
                source_class_name="HeatSourceStub",
                source_component_field_name="OptionalPortNotPublished",
                source_load_type=lt.LoadTypes.OIL,
                source_unit=lt.Units.WATT,
                source_tags=[lt.InandOutputType.HEAT_CONSUMPTION],
                source_weight=MeterFixtures.MONITORED_ONLY,
                source_instance_name=source.component_name,
                source_component_instance=source,
                allow_unconnected_mandatory=True,
            )
        ]
    )
    assert not meter.inputs and not meter.my_component_inputs


@pytest.mark.base
def test_configured_carrier_applies_only_to_wildcard_channels() -> None:
    """Catches an instance-level carrier check refusing a concrete channel on the same meter."""
    concrete_channel = DynamicConnectionChannel(
        key="auxiliary_electricity",
        tags=frozenset({lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED}),
        load_type=lt.LoadTypes.ELECTRICITY,
        unit=lt.Units.WATT,
        dispatch=DispatchRule.FORBIDDEN,
    )
    fuel_meter = MeterFixtures.fuel_meter(lt.LoadTypes.OIL)
    gas_meter = MeterFixtures.gas_meter(lt.LoadTypes.GAS)
    assert fuel_meter.configured_carrier(concrete_channel) is None
    assert gas_meter.configured_carrier(concrete_channel) is None
    assert fuel_meter.configured_carrier(FuelMeter.get_channel(FuelMeter.CONSUMPTION_UNCONTROLLED_CHANNEL)) is not None
    assert gas_meter.configured_carrier(GasMeter.get_channel(GasMeter.CONSUMPTION_UNCONTROLLED_CHANNEL)) is not None


@pytest.mark.base
def test_declarative_carrier_refusal_leaves_meter_untouched_in_a_multi_feed_batch() -> None:
    """Catches ``resolve_dynamic_connections`` creating ports for earlier feeds before refusing a later wrong carrier."""
    for meter, good_carrier, bad_carrier, flow_tag in (
        (MeterFixtures.fuel_meter(lt.LoadTypes.OIL), lt.LoadTypes.OIL, lt.LoadTypes.WOOD_CHIPS, lt.InandOutputType.HEAT_CONSUMPTION),
        (MeterFixtures.gas_meter(lt.LoadTypes.GAS), lt.LoadTypes.GAS, lt.LoadTypes.GREEN_HYDROGEN, lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED),
    ):
        initial_output_count = len(meter.outputs)
        good_source = HeatSourceStub(
            my_simulation_parameters=MeterFixtures.parameters(),
            config=HeatSourceStubConfig(component_id=ComponentID(name="good_source"), carrier=good_carrier),
        )
        bad_source = HeatSourceStub(
            my_simulation_parameters=MeterFixtures.parameters(),
            config=HeatSourceStubConfig(component_id=ComponentID(name="bad_source"), carrier=bad_carrier),
        )
        resolver = DynamicConnectionResolver(
            {"good_source": good_source, "bad_source": bad_source, MeterFixtures.METER_NAME: meter}
        )
        feeds = [
            FeedRequest(
                consumer=MeterFixtures.METER_NAME,
                source=name,
                output=HeatSourceStub.EnergyDemand,
                component_type=None,
                flow_tags=(flow_tag,),
                weight=MeterFixtures.MONITORED_ONLY,
            )
            for name in ("good_source", "bad_source")
        ]
        with pytest.raises(EnergySystemWiringError) as caught:
            resolver.resolve_target(MeterFixtures.METER_NAME, feeds)
            WiringRules.refuse(resolver.refusals)
        assert caught.value.error_id.value == "EF-30"
        assert not meter.inputs and not meter.my_component_inputs
        assert len(meter.outputs) == initial_output_count


@pytest.mark.base
@pytest.mark.parametrize(
    ("build_meter", "source_carrier", "source_unit", "flow_tags", "refusal_code"),
    [
        pytest.param(
            partial(MeterFixtures.fuel_meter, lt.LoadTypes.OIL),
            lt.LoadTypes.OIL,
            lt.Units.WATT,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            "EF-30",
            id="fuel-oil-W-refused-EF-30",
        ),
        pytest.param(
            partial(MeterFixtures.fuel_meter, lt.LoadTypes.OIL),
            lt.LoadTypes.WOOD_CHIPS,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            "EF-30",
            id="fuel-oil-wood-chips-refused-EF-30",
        ),
        pytest.param(
            partial(MeterFixtures.fuel_meter, lt.LoadTypes.OIL),
            lt.LoadTypes.ANY,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            None,
            id="fuel-oil-ANY-Wh-accepted",
        ),
        pytest.param(
            partial(MeterFixtures.fuel_meter, lt.LoadTypes.DISTRICTHEATING),
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            None,
            id="fuel-dh-heating-Wh-accepted",
        ),
        pytest.param(
            partial(MeterFixtures.fuel_meter, lt.LoadTypes.DISTRICTHEATING),
            lt.LoadTypes.WARM_WATER,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            None,
            id="fuel-dh-warm-water-Wh-accepted",
        ),
        pytest.param(
            partial(MeterFixtures.fuel_meter, lt.LoadTypes.DISTRICTHEATING),
            lt.LoadTypes.OIL,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            "EF-30",
            id="fuel-dh-oil-refused-EF-30",
        ),
        pytest.param(
            partial(MeterFixtures.gas_meter, lt.LoadTypes.GAS),
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED,),
            "EF-30",
            id="gas-h2-refused-EF-30",
        ),
        pytest.param(
            partial(MeterFixtures.gas_meter, lt.LoadTypes.GAS),
            lt.LoadTypes.ANY,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED,),
            None,
            id="gas-ANY-Wh-accepted",
        ),
        pytest.param(
            partial(MeterFixtures.gas_meter, lt.LoadTypes.GAS),
            lt.LoadTypes.GAS,
            lt.Units.KG_PER_SEC,
            (lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED,),
            "EF-30",
            id="gas-kg-per-s-without-mass-flow-refused-EF-30",
        ),
        pytest.param(
            partial(MeterFixtures.gas_meter, lt.LoadTypes.GAS),
            lt.LoadTypes.GAS,
            lt.Units.KG_PER_SEC,
            (lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED, lt.InandOutputType.MASS_FLOW),
            None,
            id="gas-kg-per-s-with-mass-flow-accepted",
        ),
        pytest.param(
            partial(MeterFixtures.gas_meter, lt.LoadTypes.GAS),
            lt.LoadTypes.GAS,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED, lt.InandOutputType.GAS_PRODUCTION),
            "EF-28",
            id="gas-tied-channels-refused-EF-28",
        ),
        pytest.param(
            MeterFixtures.heating_meter,
            lt.LoadTypes.OIL,
            lt.Units.WATT,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            "EF-30",
            id="heating-oil-W-refused-EF-30",
        ),
        pytest.param(
            MeterFixtures.heating_meter,
            lt.LoadTypes.HEATING,
            lt.Units.WATT_HOUR,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            "EF-30",
            id="heating-Wh-refused-EF-30",
        ),
        pytest.param(
            MeterFixtures.heating_meter,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            (lt.InandOutputType.HEAT_CONSUMPTION,),
            None,
            id="heating-W-accepted",
        ),
        pytest.param(
            MeterFixtures.heating_meter,
            lt.LoadTypes.HEATING,
            lt.Units.WATT,
            (lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED,),
            "EF-28",
            id="heating-unmatched-tag-refused-EF-28",
        ),
    ],
)
def test_declarative_and_imperative_paths_agree_on_which_feeds_are_refused(
    build_meter: Callable[[], DynamicComponent],
    source_carrier: lt.LoadTypes,
    source_unit: lt.Units,
    flow_tags: Tuple[lt.InandOutputType, ...],
    refusal_code: Optional[str],
) -> None:
    """Catches a feed an energy-system file is refused for and a Python wiring accepts: wrong unit, carrier or tags.

    The first case is a power in W into the fuel meter's channel in Wh, which would be summed sixtyfold at steps of 60 s.
    """
    source = MeterFixtures.heat_source(source_carrier, unit=source_unit)
    declarative_meter = build_meter()
    imperative_meter = build_meter()

    def run_declarative() -> None:
        resolver = DynamicConnectionResolver({MeterFixtures.SOURCE_NAME: source, MeterFixtures.METER_NAME: declarative_meter})
        feed = FeedRequest(
            consumer=MeterFixtures.METER_NAME,
            source=MeterFixtures.SOURCE_NAME,
            output=HeatSourceStub.EnergyDemand,
            component_type=None,
            flow_tags=flow_tags,
            weight=MeterFixtures.MONITORED_ONLY,
        )
        resolver.resolve_target(MeterFixtures.METER_NAME, [feed])
        WiringRules.refuse(resolver.refusals)

    def run_imperative() -> None:
        imperative_meter.add_component_input_and_connect(
            source_object_name=MeterFixtures.SOURCE_NAME,
            source_component_output=HeatSourceStub.EnergyDemand,
            source_load_type=source_carrier,
            source_unit=source_unit,
            source_tags=list(flow_tags),
            source_weight=MeterFixtures.MONITORED_ONLY,
        )

    if refusal_code is not None:
        with pytest.raises(EnergySystemWiringError) as declarative_err:
            run_declarative()
        assert declarative_err.value.error_id.value == refusal_code
        assert not declarative_meter.inputs and not declarative_meter.my_component_inputs
        with pytest.raises(UnfitComponentFeedError, match=f"{refusal_code}: "):
            run_imperative()
        assert not imperative_meter.inputs and not imperative_meter.my_component_inputs
    else:
        run_declarative()
        run_imperative()
        assert len(imperative_meter.inputs) == 1
