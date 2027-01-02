"""The checks of the inventory that read a system: its components, its energy ports and fluid loops, its results and meters, its costs, its run and its house."""

from __future__ import annotations

from typing import ClassVar, Tuple

from hisim.setup_rules.rule import RuleStage
from hisim.setup_rules.rule_record import RuleNature, RuleRecord


class SystemRecords:
    """Every check of the components, of their connections, of the results, the costs and the run, and of the house, the middle part of ``Inventory.RECORDS``."""

    RECORDS: ClassVar[Tuple[RuleRecord, ...]] = (
        RuleRecord(
            rule_id="components.one_kind_base", codes=("CB-01",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD,
            when="build, on the components as added, before the run prepares anything", enforcement="E",
            checks="the class inherits exactly one of the five kind bases", lives="hisim/setup_rules/components.py:OneKindBase",
            note="the sentence is hisim/component.py:ComponentKinds.problem, which ComponentKinds.of raises for a lookup of such a class",
        ),
        RuleRecord(
            rule_id="components.unique_name", codes=("CB-02",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD,
            when="build, on the components as added, before the run prepares anything", enforcement="E",
            checks="no second component with one component_id.key", lives="hisim/setup_rules/components.py:UniqueName",
        ),
        RuleRecord(
            rule_id="components.unique_output_key", codes=("CB-03",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="no two outputs with one full name", lives="hisim/setup_rules/components.py:UniqueOutputKey",
        ),
        RuleRecord(
            rule_id="components.has_outputs", nature=RuleNature.LAW, when="never (retired in PR 5)", enforcement="E",
            checks="a component registered at least one output", lives="removed from ComponentWrapper.register_component_outputs in PR 5",
            note="retired: never fired, the raise sat after a registration inside the loop; no code was allocated",
        ),
        RuleRecord(
            rule_id="components.name_is_identity", nature=RuleNature.LAW, when="build (construction)", enforcement="E",
            checks="the constructor name equals config.component_id.key; the name is an identifier; the config is a ConfigBase; no AUTO left; parameters set",
            lives="hisim/component.py:Component.__init__", note="a constructor contract, D10",
        ),
        RuleRecord(
            rule_id="components.connect_input_target", nature=RuleNature.LAW, when="build (the call)", enforcement="E",
            checks="connect_input names an existing input, once", lives="hisim/component.py:Component.connect_input",
            note="stays: fires at the call that would leave a broken component; a rule could only see the broken state afterwards (decided for PR 5)",
        ),
        RuleRecord(
            rule_id="components.default_connections_wellformed", nature=RuleNature.LAW, when="build (the call)", enforcement="E",
            checks="a default-connection list is non-empty, from one source class, and the connections asked for exist",
            lives="Component.add_default_connections, get_default_connections; hisim/dynamic_component.py",
            note="stays: fires at the call that would leave a broken component; a rule could only see the broken state afterwards (decided for PR 5)",
        ),
        RuleRecord(
            rule_id="components.load_type_agrees", nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD, when="build", enforcement="E",
            codes=("CB-04",), checks="input and output share a load type (ANY matches)", lives="hisim/setup_rules/components.py:LoadTypeAgrees",
            note="one rule with EF-30",
        ),
        RuleRecord(
            rule_id="components.unit_agrees", nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD, when="build", enforcement="E / L",
            codes=("CB-05",), checks="concrete units agree; Units.ANY warns", lives="hisim/setup_rules/components.py:UnitAgrees",
            note="the warning for Units.ANY on one side stays with the connection, hisim/component_wrapper.py:ComponentWrapper.connect_inputs",
        ),
        RuleRecord(
            rule_id="components.mandatory_input_connected", nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD, when="build", enforcement="E / L",
            codes=("CB-06",), checks="a mandatory input has a source (allow_unconnected_mandatory warns)",
            lives="hisim/setup_rules/components.py:MandatoryInputConnected",
            note=(
                "see §6.8; one rule with EF-31; the warning for allow_unconnected_mandatory stays with the connection, "
                "hisim/component_wrapper.py:ComponentWrapper.connect_inputs"
            ),
        ),
        RuleRecord(
            rule_id="components.auto_connect_possible", nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD, when="build", enforcement="E",
            codes=("CB-07",), checks="automatic connection finds default connections and one matching source",
            lives="hisim/setup_rules/components.py:AutoConnectPossible",
        ),
        RuleRecord(
            rule_id="components.no_duplicate_dynamic_feed", nature=RuleNature.LAW, when="build (the call)", enforcement="E",
            checks="one source output enters a dynamic component once", lives="hisim/dynamic_component.py:DynamicComponent.add_component_input_and_connect",
            note=(
                "the imperative twin of EF-25; stays: fires at the call that would leave a broken component; a rule could only see the broken state "
                "afterwards (decided for PR 5)"
            ),
        ),
        RuleRecord(
            rule_id="components.dynamic_feed_fits_channel", nature=RuleNature.LAW, when="build (the call and input connection)", enforcement="E",
            checks="a feed wired in Python selects one channel of the aggregator and has its load type, unit and carrier",
            lives="hisim/dynamic_component.py:DynamicComponent._refuse_unfit_feed; hisim/dynamic_component.py:DynamicComponent.refuse_unfit_connected_feeds",
            note="the imperative twin of EF-28 and EF-30; checked at wiring and again on the bound source output in ComponentWrapper.connect_inputs",
        ),
        RuleRecord(
            rule_id="components.dispatch_port_unique", nature=RuleNature.LAW, when="build (the call)", enforcement="E",
            checks="an aggregator has no two dispatch ports of one name or one type on one weight",
            lives="DynamicComponent._refuse_a_dispatch_port_this_aggregator_already_has",
            note="stays: fires at the call that would leave a broken component; a rule could only see the broken state afterwards (decided for PR 5)",
        ),
        RuleRecord(
            rule_id="components.default_connection_tag", nature=RuleNature.LAW, when="build (the call)", enforcement="E",
            checks="a default connection's tag is carried by its target output", lives="DynamicComponent.connect_with_dynamic_connections_list",
            note="stays: fires at the call that would leave a broken component; a rule could only see the broken state afterwards (decided for PR 5)",
        ),
        RuleRecord(
            rule_id="components.channel_declared", nature=RuleNature.LAW, when="build / run", enforcement="E",
            checks="an aggregator asks only for a channel it declares", lives="DynamicComponent.get_channel", note="an internal contract",
        ),
        RuleRecord(
            rule_id="components.cost_relevance_declared", codes=("CB-08",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD,
            when="build, on the components as added, before the run prepares anything", enforcement="E",
            checks="with COMPUTE_LIFECYCLE_COSTS or an option implying it: no class with cost_relevance UNDECLARED",
            lives="hisim/setup_rules/components.py:CostRelevanceDeclared",
            note="the first half of Simulator.check_cost_declarations, split from components.priced_has_cost_facts in PR 5",
        ),
        RuleRecord(
            rule_id="components.priced_has_cost_facts", codes=("CB-09",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD,
            when="build, on the components as added, before the run prepares anything", enforcement="E",
            checks="with COMPUTE_LIFECYCLE_COSTS or an option implying it: a PRICED class has get_cost_facts or an adapter entry",
            lives="hisim/setup_rules/components.py:PricedHasCostFacts",
            note=(
                "the second half of Simulator.check_cost_declarations, split from components.cost_relevance_declared in PR 5: two refusals, "
                "two errors (UnpriceableComponentError)"
            ),
        ),
        RuleRecord(
            rule_id="components.metered_exchanges_readable", codes=("CB-15",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD,
            when="build, on the components as added, before the run prepares anything", enforcement="E",
            checks=(
                "no component declares a carrier or an output in two metered exchanges; with lifecycle costs requested, a METER "
                "declares an exchange and a FREE_OF_COST component none"
            ),
            lives="hisim/setup_rules/components.py:MeteredExchangesReadable",
            note="the energy balance and the bill read the exchanges through the same functions (hisim/contracts/metering.py)",
        ),
        RuleRecord(
            rule_id="components.source_output_registered", codes=("CB-10",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD,
            when="build", enforcement="E", checks="every connected input's source output belongs to an added component",
            lives="hisim/setup_rules/components.py:SourceOutputRegistered",
        ),
        RuleRecord(
            rule_id="components.kind_in_evaluation_order", codes=("CB-11",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD,
            when="build", enforcement="E", checks="every kind is in EvaluationOrder.KINDS", lives="hisim/setup_rules/components.py:KindInEvaluationOrder",
        ),
        RuleRecord(
            rule_id="components.no_physics_cycle", codes=("CB-12",), nature=RuleNature.DOMAIN, target="components", stage=RuleStage.BUILD, when="build",
            enforcement="L", checks="the L1 device-before-store constraints form no cycle", lives="hisim/setup_rules/components.py:NoPhysicsCycle",
            note="the cycles are found by hisim/evaluation_order.py:PhysicsOrder.ordered, through hisim/evaluation_order.py:evaluation_order_of",
        ),
        RuleRecord(
            rule_id="components.no_l2_cycle", codes=("CB-13",), nature=RuleNature.DOMAIN, target="components", stage=RuleStage.BUILD, when="build",
            enforcement="L", checks="L2 controllers read one another in no cycle", lives="hisim/setup_rules/components.py:NoL2Cycle",
            note="the cycles are found by hisim/evaluation_order.py:L2Order.ordered, through hisim/evaluation_order.py:evaluation_order_of",
        ),
        RuleRecord(
            rule_id="components.not_empty", codes=("CB-14",), nature=RuleNature.LAW, target="components", stage=RuleStage.BUILD,
            when="build, on the components as added, before the run prepares anything", enforcement="E",
            checks="the run has at least one component and one column", lives="hisim/setup_rules/components.py:NotEmpty",
        ),
        RuleRecord(
            rule_id="energy_ports.loop_pairing", codes=("EP-01",), nature=RuleNature.LAW, target="energy_ports", stage=RuleStage.BUILD,
            when="build; again after the run", enforcement="E", checks="an end's other end declares the loop; a loop has exactly one supplier",
            lives="hisim/setup_rules/energy_ports.py:LoopPairing",
            note=(
                "the loop ends are resolved by hisim/postprocessing/energy_balance/ports.py:Wiring.loops, "
                "which the balance after the run reads again (results.loop_faults)"
            ),
        ),
        RuleRecord(
            rule_id="energy_ports.one_reader_per_flow", codes=("EP-02",), nature=RuleNature.LAW, target="energy_ports", stage=RuleStage.BUILD,
            when="build; after the run", enforcement="E", checks="a loop's mass flow is read by one loop-declaring component",
            lives="hisim/setup_rules/energy_ports.py:OneReaderPerFlow",
            note=(
                "the loop ends are resolved by hisim/postprocessing/energy_balance/ports.py:Wiring.loops, "
                "which the balance after the run reads again (results.loop_faults)"
            ),
        ),
        RuleRecord(
            rule_id="energy_ports.no_loop_on_a_node", codes=("EP-03",), nature=RuleNature.LAW, target="energy_ports", stage=RuleStage.BUILD,
            when="build; after the run", enforcement="E", checks="an exempt component or a meter declares no loop end",
            lives="hisim/setup_rules/energy_ports.py:NoLoopOnANode",
            note=(
                "the loop ends are resolved by hisim/postprocessing/energy_balance/ports.py:Wiring.loops, "
                "which the balance after the run reads again (results.loop_faults, which refuses an end on a node after the run as well)"
            ),
        ),
        RuleRecord(
            rule_id="energy_ports.receiver_unambiguous", codes=("EP-04",), nature=RuleNature.LAW, target="energy_ports", stage=RuleStage.BUILD, when="build",
            enforcement="E",
            checks="an output port read through paired inputs by one component; a non-metered PRODUCTION port read by one declared component unless an input is tagged",
            lives="hisim/setup_rules/energy_ports.py:ReceiverUnambiguous",
        ),
        RuleRecord(
            rule_id="energy_ports.input_port_pairs", codes=("EP-05",), nature=RuleNature.LAW, target="energy_ports", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="an input port pairs with the output port it reads (same carrier, opposite role)",
            lives="hisim/setup_rules/energy_ports.py:InputPortPairs",
        ),
        RuleRecord(
            rule_id="energy_ports.room_heat_needs_receiver", codes=("EP-06",), nature=RuleNature.DOMAIN, target="energy_ports", stage=RuleStage.BUILD,
            when="build", enforcement="E", checks="a PRODUCTION port of ROOM_HEAT and an output for the room air are read by a component",
            lives="hisim/setup_rules/energy_ports.py:RoomHeatNeedsReceiver",
            note=", waived for demo and plant",
        ),
        RuleRecord(
            rule_id="fluid_loops.loop_tagged_whole", codes=("FL-01",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a port set tags all four loop quantities", lives="hisim/setup_rules/fluid_loops.py:LoopTaggedWhole",
            note=(
                "the loops tagged by half are found by hisim/component.py:FluidLoopPortSet.half_tagged, which FluidLoopPortSet.group "
                "refuses again (FluidLoopError) when port sets are asked for outside a build"
            ),
        ),
        RuleRecord(
            rule_id="fluid_loops.far_end_tagged", codes=("FL-02",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a tagged flow is read by, or fed from, a tagged channel", lives="hisim/setup_rules/fluid_loops.py:FarEndTagged",
        ),
        RuleRecord(
            rule_id="fluid_loops.flow_read_once", codes=("FL-03",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="one flow out is read by one flow in (a split needs a valve)", lives="hisim/setup_rules/fluid_loops.py:FlowReadOnce",
        ),
        RuleRecord(
            rule_id="fluid_loops.closes", codes=("FL-04",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a wired port set's flow out is read and its flow in fed", lives="hisim/setup_rules/fluid_loops.py:LoopCloses",
        ),
        RuleRecord(
            rule_id="fluid_loops.wired_whole", codes=("FL-05",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="flows and temperatures are connected together, or neither", lives="hisim/setup_rules/fluid_loops.py:WiredWhole",
        ),
        RuleRecord(
            rule_id="fluid_loops.temperature_follows_flow", codes=("FL-06",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD,
            when="build", enforcement="E", checks="a member's temperature in reads the member whose flow it reads",
            lives="hisim/setup_rules/fluid_loops.py:TemperatureFollowsFlow",
        ),
        RuleRecord(
            rule_id="fluid_loops.one_carrier_one_fluid", codes=("FL-07",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD,
            when="build", enforcement="E", checks="all members state one carrier and one fluid", lives="hisim/setup_rules/fluid_loops.py:OneCarrierOneFluid",
        ),
        RuleRecord(
            rule_id="fluid_loops.one_pump_owner", codes=("FL-08",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="exactly one member pumps", lives="hisim/setup_rules/fluid_loops.py:OnePumpOwner",
        ),
        RuleRecord(
            rule_id="fluid_loops.without_circuit_loop_connected", codes=("FL-09",), nature=RuleNature.LAW, target="fluid_loops", stage=RuleStage.BUILD,
            when="build", enforcement="E", checks="a reader of a storage's end-temperature-without-circuit output reads a connected loop",
            lives="hisim/setup_rules/fluid_loops.py:WithoutCircuitLoopConnected",
        ),
        RuleRecord(
            rule_id="results.finite", codes=("AR-01",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN, when="after the run, first",
            enforcement="E", checks="no result column holds NaN or inf unless its output declares may_be_non_finite; one column per output",
            lives="hisim/setup_rules/results.py:Finite",
        ),
        RuleRecord(
            rule_id="results.all_rows", codes=("AR-02",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN, when="after the run",
            enforcement="E", checks="the table has one row per timestep", lives="hisim/setup_rules/results.py:AllRows",
            note="moved from hisim/simulator.py:Simulator.prepare_post_processing, which now indexes whatever rows it has",
        ),
        RuleRecord(
            rule_id="results.port_finite", codes=("AR-03",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN, when="after the run",
            enforcement="E", checks="a declared port is finite in every step", lives="hisim/setup_rules/results.py:PortFinite",
            note=(
                "a rule of its own beside results.finite, requiring it: a port of an output that declares may_be_non_finite is checked only "
                "here, and its fault raises EnergyBalanceError as before"
            ),
        ),
        RuleRecord(
            rule_id="results.component_balance_closes", codes=("AR-04",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN,
            when="after the run", enforcement="E",
            checks="per component, |consumption − production − loss − stored change| ≤ max(1e-6 kWh, 0.1 % of throughput) over the run and per step (Tolerance)",
            lives="hisim/setup_rules/results.py:ComponentBalanceCloses",
            note="the balance is computed by hisim/postprocessing/energy_balance/check.py:BalanceCheck.balance, run",
        ),
        RuleRecord(
            rule_id="results.link_closes", codes=("AR-05",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN, when="after the run",
            enforcement="E", checks="every PRODUCTION→CONSUMPTION transfer between declared components is booked by both sides within max(1e-6 kWh, 0.1 %)",
            lives="hisim/setup_rules/results.py:LinkCloses",
            note=(
                "the links are computed by hisim/postprocessing/energy_balance/check.py:BalanceCheck.links; "
                "hisim/postprocessing/energy_balance/ports.py:DeclaredPorts.declared_links"
            ),
        ),
        RuleRecord(
            rule_id="results.loop_faults", codes=("AR-06",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN, when="after the run",
            enforcement="E", checks="the loop rules of §6.5 on the run's columns, plus: an open end pumps no water",
            lives="hisim/setup_rules/results.py:LoopFaults",
            note=(
                "the breaches are found by hisim/postprocessing/energy_balance/ports.py:DeclaredPorts.add_loops, Wiring.loops; "
                "an end on an exempt component or a meter is one of them since this rule moved, no ValueError"
            ),
        ),
        RuleRecord(
            rule_id="results.loop_columns", codes=("AR-07",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN, when="after the run",
            enforcement="E", checks="a loop's mass flow is never negative, the timestep positive; the columns a port, loop or exchange names exist",
            lives="hisim/setup_rules/results.py:ColumnsReadable",
            note=(
                "the faults are recorded by hisim/postprocessing/energy_balance/ports.py:DeclaredPorts.collect, add_input_ports, add_loops "
                "(LoopColumns.refusal), read_meters, which raised a ValueError for each before"
            ),
        ),
        RuleRecord(
            rule_id="results.no_port_on_a_node", nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN, when="after the run", enforcement="E",
            checks="an exempt component or a meter declares no port",
            codes=("AR-08",), lives="hisim/setup_rules/results.py:NoPortOnANode",
            note="the faults are recorded by hisim/postprocessing/energy_balance/ports.py:DeclaredPorts.node_port_fault, which raised a ValueError before",
        ),
        RuleRecord(
            rule_id="meters.meter_balance", codes=("MT-01",), nature=RuleNature.LAW, target="meters", stage=RuleStage.AFTER_RUN, when="after the run",
            enforcement="E (conditional)",
            checks="per meter and carrier, import − export equals the ports it reads, within tolerance; enforced only while nothing is undeclared (Q-H)",
            lives="hisim/setup_rules/meters.py:MeterBalanceAgrees",
            note="the meter balance and its Q-H switch are computed by hisim/postprocessing/energy_balance/meters.py:MeterBalance.of, MeterCheck.failing",
        ),
        RuleRecord(
            rule_id="meters.metered_port_has_a_meter", codes=("MT-02",), nature=RuleNature.DOMAIN, target="meters", stage=RuleStage.AFTER_RUN,
            when="after the run", enforcement="E (conditional)",
            checks="a metered port's peer is a meter or a component; enforced only while nothing is undeclared",
            lives="hisim/setup_rules/meters.py:MeteredPortHasAMeter",
            note=(
                ", waived for demo; the unmetered ports and their Q-H switch are computed by hisim/postprocessing/energy_balance/ports.py:"
                "DeclaredPorts.unmetered and hisim/postprocessing/energy_balance/meters.py:MeterCheck.failing_unmetered"
            ),
        ),
        RuleRecord(
            rule_id="results.port_linked", codes=("AR-09",), nature=RuleNature.DOMAIN, target="results", stage=RuleStage.AFTER_RUN, when="after the run",
            enforcement="E (since the acceptance of the complete Sankeys, PR 6)", checks="a non-idle port has a peer",
            lives="hisim/setup_rules/results.py:PortLinked",
            note=(
                "waived for demo (owner decision 2026-11-07: a demo's occupancy without a building leaves its room heat unlinked); "
                "the unlinked ports are computed by hisim/postprocessing/energy_balance/ports.py:DeclaredPorts.unlinked"
            ),
        ),
        RuleRecord(
            rule_id="results.component_declared", codes=("AR-10",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN, when="after the run",
            enforcement="E", checks="a component declares ports or is exempt with a reason",
            lives="hisim/setup_rules/results.py:ComponentDeclared",
            note="waived for demo; the undeclared components are found by hisim/postprocessing/energy_balance/ports.py:DeclaredPorts.collect",
        ),
        RuleRecord(
            rule_id="results.heating_only_loop_never_cools", codes=("AR-11",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN,
            when="after the run", enforcement="E",
            checks="no supplier of a fluid loop that may not cool (a member says may_cool=False) removes more than 1 W from its fluid in a step",
            lives="hisim/setup_rules/results.py:HeatingOnlyLoopNeverCools",
            note=(
                "added after the inventory (bead hisim-false-cooling-edge-7130), the heating-only check of §3.4 and §3.5 of "
                "roadmap/fluid_loops_spec.md; a negative heat within the noise is no cooling, and the balance books it as the "
                "loop's heat (hisim/postprocessing/energy_balance/ports.py:DeclaredPorts.book_by_the_supplier_s_sign)"
            ),
        ),
        RuleRecord(
            rule_id="results.fluid_loop_mass_conserved", codes=("AR-12",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN,
            when="after the run", enforcement="E",
            checks="every member of a fluid loop sends on the mass flow that arrives at it, within 1e-4 kg/s in every step, at the pump owner 1e-4 kg/s "
            "for each of the other members",
            lives="hisim/setup_rules/results.py:FluidLoopMassConserved",
            note="added after the inventory (bead hisim-fluid-loop-post-run-check-vnw7); raises FluidLoopConservationError, a kind of EnergyBalanceError",
        ),
        RuleRecord(
            rule_id="results.fluid_loop_energy_conserved", codes=("AR-13",), nature=RuleNature.LAW, target="results", stage=RuleStage.AFTER_RUN,
            when="after the run", enforcement="L",
            checks="the heat a member of a fluid loop tags as booked is the heat its fluid carries, within max(1 W, 0.1 %, m c 1e-4 K) in every step",
            lives="hisim/setup_rules/results.py:FluidLoopEnergyConserved",
            note="added after the inventory (bead hisim-fluid-loop-post-run-check-vnw7); only logs until bead hisim-fluid-loop-energy-check-on-lpv9",
        ),
        RuleRecord(
            rule_id="costs.lifecycle_engine", nature=RuleNature.LAW, when="post-processing", enforcement="E / L",
            checks="the cost engine finished; CostDataError always propagates, other errors fail only with require_lifecycle_costs",
            lives="hisim/simulator.py:Simulator.compute_lifecycle_costs", note="the engine's own policy",
        ),
        RuleRecord(
            rule_id="run.write_guard", nature=RuleNature.LAW, when="every write", enforcement="E",
            checks="no write outside the calculation's directories; one result directory per calculation; not under hisim/inputs",
            lives="hisim/write_guard.py:WriteGuard._hook, CalculationDirectories", note="not a rule on a system",
        ),
        RuleRecord(
            rule_id="run.simulation_window", nature=RuleNature.LAW, when="load", enforcement="E",
            checks="the step divides a day, the span is whole days in one year, the start is midnight; weather_year, part_load_above_seconds, cache_directories valid",
            lives="hisim/simulationparameters.py:SimulationParameters.validated_window and siblings", note="parameters, not the system",
        ),
        RuleRecord(
            rule_id="run.convergence", nature=RuleNature.LAW, when="per step", enforcement="E",
            checks="a step converges within max(100, 100·s/60) passes; after 10 it is forced", lives="Simulator.process_one_timestep", note="the loop",
        ),
        RuleRecord(
            rule_id="run.post_processing_options", nature=RuleNature.LAW, when="post-processing", enforcement="E",
            checks="KPI JSON needs COMPUTE_KPIS; network charts need MAKE_NETWORK_CHARTS and dot",
            lives="PostProcessor.run and siblings",
        ),
        RuleRecord(
            rule_id="run.kpi_consistency", nature=RuleNature.LAW, when="post-processing", enforcement="E",
            checks=(
                "self-sufficiency, relative demand, self-consumption ≤ 100 %; batteries publish their stored-energy increase; KPI entries have a source, a tag, a "
                "unique address"
            ),
            lives="hisim/postprocessing/kpi_computation/kpi_preparation.py, hisim/contracts/kpi_structure.py, hisim/contracts/kpi_address.py",
            note="the HTW Berlin definitions are a prosumer household's, noted",
        ),
        RuleRecord(
            rule_id="run.economics", nature=RuleNature.RESIDENTIAL, when="post-processing", enforcement="E",
            checks=(
                "declared energy ports and metered exchanges for electricity balance and delivered heat; EconomicContext (tenancy, envelope), perspectives "
                "(owner-occupier, landlord, tenant), the subsidy context (dwelling units, household size)"
            ),
            lives="hisim/economics/bridge.py, adapter.py, perspectives.py, subsidies/context.py",
            note="the cost engine is a household's; scoped when the engine runs for a commercial case",
        ),
        RuleRecord(
            rule_id="house.heat_distribution_system_needs_building", nature=RuleNature.BUILDING, when="build (EF-31)", enforcement="E",
            checks="a heat distribution system and its controller need a building: only a Building feeds the room temperature both must read",
            lives="hisim/components/heat_distribution_system/heat_distribution_system.py:HeatDistribution.__init__, HeatDistributionController.__init__",
            note="right for any heated building",
        ),
        RuleRecord(
            rule_id="house.room_temperature_controllers_need_building", nature=RuleNature.BUILDING, when="build (EF-31)", enforcement="E",
            checks=(
                "room-temperature controllers need a building: mandatory indoor temperature: AirConditioner, AirConditionerController, "
                "L1CHPController, ElectricHeatingController, IdealizedElectricHeaterController, WindowController"
            ),
            lives=(
                "hisim/components/air_conditioner/air_conditioner.py, generic_chp/controller.py, generic_electric_heating.py, "
                "idealized_electric_heater.py, window_controller.py"
            ),
            note="right for any heated building",
        ),
        RuleRecord(
            rule_id="house.heating_season_input", nature=RuleNature.BUILDING, when="build", enforcement="E",
            checks=(
                "heating-season input: boiler, district heating, electric heating, idealized heater, heat-pump space heating and HDS "
                "controllers read HeatingSeason from the heating curve, which decides it from the weather's three-day "
                "past mean at the configured heating limit (default 15 °C); every building reads it too, mandatory "
                "(CB-06, EF-31): its demand heats only in the heating season and cools only outside it; the window "
                "controller reads it, because occupants leave the windows shut beside a cooling device only outside it"
            ),
            lives=(
                "hisim/components/generic_boiler/boiler.py, generic_district_heating.py, generic_electric_heating.py, idealized_electric_heater.py, "
                "more_advanced_heat_pump/controller_space_heating.py, "
                "heating_curve.py:HeatingCurveController.is_heating_season, weather/calculation.py:calculate_previous_three_days_average_outside_temperature, "
                "building/building.py:Building.__init__, window_controller.py:WindowController.__init__"
            ),
            note="a process-heat boiler has no season; a commercial building has one",
        ),
        RuleRecord(
            rule_id="house.opening_windows_need_window_controller", nature=RuleNature.BUILDING, when="build (EF-31)", enforcement="E",
            checks=(
                "a building whose occupants open the windows (enable_opening_windows) needs a window controller: the share of the "
                "step the windows are open is then a mandatory input (CB-06, EF-31)"
            ),
            lives="hisim/components/building/building.py:Building.__init__", note="right for any building whose windows somebody opens",
        ),
        RuleRecord(
            rule_id="house.building_without_residents_warns", nature=RuleNature.RESIDENTIAL, when="first step", enforcement="L",
            checks="a building without residents warns: HeatingByResidents and HeatingByDevices optional; 0 W when unconnected",
            lives="hisim/components/building/building.py:Building.warn_about_unconnected_internal_heat_gains",
            note="D11 adds residents to the one setup that lacks them",
        ),
        RuleRecord(
            rule_id="house.tabula_windows_scaling_apartments", nature=RuleNature.RESIDENTIAL, when="build", enforcement="E",
            checks=(
                "TABULA windows, scaling, apartments: a row with no reference window area is refused; floor area and base area exclusive; apartments ≥ 0 (else floor "
                "area / 92.1 m²), at least one"
            ),
            lives="hisim/components/building/tabula_derivation.py", note="TABULA is residential",
        ),
        RuleRecord(
            rule_id="house.design_heating_load", nature=RuleNature.BUILDING, when="build (sizing)", enforcement="E",
            checks="the design heating load: (H_tr + H_ve)·(T_in − T_ref), DIN EN 12831 steady state",
            lives="hisim/components/building/model_parameters.py:get_max_thermal_building_demand", note="the same law for both uses",
        ),
        RuleRecord(
            rule_id="house.building_provides_facts", nature=RuleNature.BUILDING, when="build", enforcement="E",
            checks="the building provides the facts: heating load, apartments, floor area, roof area, set points; a consumer without a building fails EF-4A",
            lives="hisim/components/building/config.py:SIZING_CONTRIBUTIONS", note="(apartments: R)",
        ),
        RuleRecord(
            rule_id="house.per_apartment_sizing_laws", nature=RuleNature.RESIDENTIAL, when="build", enforcement="E",
            checks="per-apartment sizing laws: DHW tank 250 l per apartment; collector 4 m² per apartment; boiler floor 2,500 W per apartment",
            lives="hisim/components/simple_water_storage.py:SimpleDHWStorageConfig.VOLUME_LAW; solar_thermal_system/solar_thermal_system.py; generic_boiler/boiler.py",
            note="commercial laws per use",
        ),
        RuleRecord(
            rule_id="house.rooftop_pv_needs_roof_area_buffer", nature=RuleNature.BUILDING, when="build", enforcement="E",
            checks="rooftop PV needs a roof area; a buffer needs the generator's power",
            lives="hisim/components/generic_pv_system/config.py:_rooftop_power_in_watt; simple_water_storage.py:_buffer_volume_in_liter", note="/ L",
        ),
        RuleRecord(
            rule_id="house.domestic_hot_water", nature=RuleNature.RESIDENTIAL, when="per step", enforcement="E",
            checks="domestic hot water: tap 45 °C, fresh water 10 °C, 2,000 kWh/a per household",
            lives="hisim/components/shared/__init__.py:HouseholdWarmWaterDemandConfig", note="per use for commercial",
        ),
        RuleRecord(
            rule_id="house.heating_curve_design_day", nature=RuleNature.BUILDING, when="build / step", enforcement="E",
            checks="heating-curve design day: the reference temperature is below the set point; the load fraction ≥ 0",
            lives="hisim/components/heating_curve.py:HeatingCurveController.__init__",
        ),
        RuleRecord(
            rule_id="house.comfort_bands", nature=RuleNature.BUILDING, when="build / step", enforcement="E",
            checks=(
                "comfort bands: by default the building's two set points may overlap because its demand heats only in the "
                "heating season and cools only outside it, whereas with both_set_points_every_step effective heating <= "
                "cooling is enforced on every step"
            ),
            lives="building/building.py:Building.set_temperature_held_in_celsius",
            note="the band's values by use",
        ),
        RuleRecord(
            rule_id="house.cooling_through_emitter_needs_floor_heating", nature=RuleNature.BUILDING, when="build / step", enforcement="E",
            checks="cooling through the emitter needs floor heating; HDS cooling needs cooling_enabled",
            lives="hisim/components/more_advanced_heat_pump/controller_space_heating.py; heat_distribution_system/heat_distribution_system.py",
        ),
        RuleRecord(
            rule_id="house.household_occupancy", nature=RuleNature.RESIDENTIAL, when="build", enforcement="E",
            checks=(
                "a household occupancy: one household per connector (more through the LPG); a predefined profile exists; a car's driving names one car of one "
                "household of one occupancy; a car runs on electricity or diesel"
            ),
            lives="hisim/components/lpg_household.py; generic_car/driving.py:CarDrivingStep.car_of; generic_car/car.py:CarConfig",
        ),
        RuleRecord(
            rule_id="house.substation_dhw_share", nature=RuleNature.BUILDING, when="per step", enforcement="E",
            checks="substation DHW share: in parallel mode the DHW load is below the connected load",
            lives="hisim/components/generic_district_heating.py",
        ),
        RuleRecord(
            rule_id="house.storage_s_converged_temperature", nature=RuleNature.COMPONENT, when="per step", enforcement="E",
            checks="the storage's converged temperature: the mean water temperature in [0, 90] °C after convergence",
            lives="hisim/components/simple_water_storage.py:SimpleWaterStorage.check_converged_mean_water_temperature (the one non-empty i_doublecheck)",
            note="a domestic tank's cap; a process tank would raise it",
        ),
        RuleRecord(
            rule_id="house.loop_carriers", nature=RuleNature.COMPONENT, when="declaration", enforcement="E",
            checks="the loop carriers: SPACE_HEATING_HEAT, DOMESTIC_HOT_WATER_HEAT, AMBIENT_HEAT", lives="hisim/contracts/energy_ports.py:FluidLoop.LOOP_CARRIERS",
            note="a process-heat loop needs a carrier",
        ),
    )
