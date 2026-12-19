"""The controlled-participant path of an aggregator, driven end to end from a file.

An energy management system does two things with a battery: it measures what the battery draws
and it tells the battery what to draw. The first is an ordinary feed. The second is the dispatch
back-channel — an output the aggregator grows for exactly this participant and a wire from that
output into the participant's own input — and it is the one part of the wiring stage that a
minimal household never exercises, because a meter only measures.

The tests here build the smallest system that has a controlled participant: a weather station,
an occupancy, a photovoltaic array, a battery, the energy management system that ranks them, and
the meter that measures the grid exchange. Neither the array nor the battery has presets yet, so
both are written as complete ``config`` blocks, which the format allows for exactly this reason.
The positive tests run a simulated day and look at the wires and the results; the negative tests
pin the rejections that make the rule unambiguous — a controlled participant whose signal nobody
consumes leaves a mandatory input unfed, an author may not reach the derived output from the
participant's side because that name is not in the file they are reading, and no two participants
may end up sharing one control signal, which an aggregator matches by tags and weight and could
therefore never tell apart. The ambiguity rejections — a claim two feeds share, and a claim a port
the aggregator already publishes would answer — are provoked on the resolver, because nothing a
file builds publishes a control signal before resolution any more (F-1) and no aggregator arranges
its ports that way today.

Each test states the failure mode it catches.
"""

from pathlib import Path
from typing import ClassVar

import pytest

from hisim import loadtypes as lt
from hisim.components.advanced_battery_bslib import Battery, BatteryConfig
from hisim.components.controller_l2_energy_management_system import (
    EMSConfig,
    L2GenericEnergyManagementSystem,
)
from hisim.config import SizingContext
from hisim.energy_system.channels import FeedRequest
from hisim.energy_system.errors import EnergySystemWiringError
from hisim.energy_system.executor import build_energy_system, run_energy_system
from hisim.energy_system.feed_resolution import DynamicConnectionResolver
from hisim.energy_system.model import DispatchSpec
from hisim.simulationparameters import SimulationParameters
from tests.functions_for_testing import WiringRules


class Household:
    """The PV-battery-EMS household the tests vary one line at a time.

    The array and the battery are complete ``config`` blocks copied from their legacy default
    factories, so that the test depends on nothing the component sweep has yet to deliver. The
    aggregator's participants are written out in full — production, uncontrolled consumption and
    the controlled battery — because a controlled participant cannot be a bare item: the class's
    default feeds carry no dispatch target, and the storage channel requires one. The household has no building whose
    technical room the battery could follow, so the battery is pinned outdoors.
    """

    #: The battery's controlled feed as it must be written: the dispatch block names the input.
    BATTERY_FEED_WITH_TARGET: ClassVar[str] = """      - from: battery.AcBatteryPowerUsed
        component_type: BATTERY
        tags: [ELECTRICITY_CONSUMPTION_EMS_CONTROLLED]
        weight: 6
        dispatch: {target_input: LoadingPowerInput}
"""

    #: The same feed with a dispatch signal nobody consumes.
    BATTERY_FEED_WITHOUT_TARGET: ClassVar[str] = """      - from: battery.AcBatteryPowerUsed
        component_type: BATTERY
        tags: [ELECTRICITY_CONSUMPTION_EMS_CONTROLLED]
        weight: 6
        dispatch: {}
"""

    #: The battery's charging limits, which the aggregator measures to compute the battery's share of a surplus.
    BATTERY_LIMIT_FEEDS: ClassVar[str] = """      - from: battery.MaximumChargingPowerInWatt
        component_type: BATTERY
        tags: [MAXIMUM_CHARGING_POWER]
        weight: 999
      - from: battery.MinimumChargingPowerInWatt
        component_type: BATTERY
        tags: [MINIMUM_CHARGING_POWER]
        weight: 999
"""

    #: An author trying to wire the derived output from the battery's side.
    BATTERY_WIRE_ONTO_DERIVED_PORT: ClassVar[str] = """    inputs:
      - input: LoadingPowerInput
        from: ems.DispatchTobattery_LoadingPowerInput
"""

    @classmethod
    def text(cls, battery_feed: str, battery_inputs: str = "") -> str:
        """Assembles the file.

        Args:
            battery_feed: The battery's item in the aggregator's ``inputs`` list.
            battery_inputs: An optional ``inputs`` block on the battery entry itself.

        Returns:
            The complete energy-system text.
        """
        return f"""schema_version: 3
name: pv battery ems household
setup_kind: demo
components:
  weather:
    class: hisim.components.weather.Weather
    preset: aachen
  occupancy:
    class: hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector
    preset: couple_both_at_work
  pv:
    class: hisim.components.generic_pv_system.PVSystem
    config:
      time: 2019
      location: Aachen
      module_name: Trina Solar TSM-435NE09RC.05
      integrate_inverter: true
      inverter_name: "Enphase Energy Inc : IQ8P-3P-72-E-DOM-US [208V]"
      module_database: CEC_MODULE_DATABASE
      inverter_database: CEC_INVERTER_DATABASE
      power_in_watt: 10000.0
      installation_location: OUTDOORS
      azimuth: 180
      tilt: 30
      share_of_maximum_pv_potential: 1.0
      load_module_data: false
      source_weight: 0
      device_co2_footprint_in_kg: null
      investment_costs_in_euro: null
      lifetime_in_years: null
      maintenance_costs_in_euro_per_year: null
      subsidy_as_percentage_of_investment_costs: null
      predictive_control: false
      prediction_horizon: null
    inputs:
      - weather
  battery:
    class: hisim.components.advanced_battery_bslib.Battery
    config:
      source_weight: 1
      system_id: SG1
      custom_pv_inverter_power_generic_in_watt: 5000.0
      custom_battery_capacity_generic_in_kilowatt_hour: 10
      charge_in_kwh: 0
      discharge_in_kwh: 0
      device_co2_footprint_in_kg: null
      investment_costs_in_euro: null
      lifetime_in_years: null
      maintenance_costs_in_euro_per_year: null
      subsidy_as_percentage_of_investment_costs: null
      lifetime_in_cycles: 5000.0
      installation_location: OUTDOORS
{battery_inputs}  ems:
    class: hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem
    preset: optimize_own_consumption
    inputs:
      - from: occupancy.ElectricalPowerConsumption
        tags: [ELECTRICITY_CONSUMPTION_UNCONTROLLED]
        weight: 999
      - from: pv.ElectricityOutput
        component_type: PV
        tags: [ELECTRICITY_PRODUCTION]
        weight: 999
{battery_feed}{cls.BATTERY_LIMIT_FEEDS}  meter:
    class: hisim.components.electricity_meter.ElectricityMeter
    preset: standard
    inputs:
      - from: battery.ChargingPower
        tags: [ELECTRICITY_CONSUMPTION_UNCONTROLLED]
        weight: 999
      - from: battery.DischargingPower
        tags: [ELECTRICITY_PRODUCTION]
        weight: 999
      - from: occupancy.ElectricalPowerConsumption
        tags: [ELECTRICITY_CONSUMPTION_UNCONTROLLED]
        weight: 999
      - from: pv.ElectricityOutput
        component_type: PV
        tags: [ELECTRICITY_PRODUCTION]
        weight: 999
"""

    @classmethod
    def write(cls, directory: Path, battery_feed: str, battery_inputs: str = "") -> Path:
        """Writes the file into a test directory.

        Args:
            directory: The test's temporary directory.
            battery_feed: See :meth:`text`.
            battery_inputs: See :meth:`text`.

        Returns:
            The path of the written file.
        """
        path = directory / "pv_battery_ems.energy_system.yaml"
        path.write_text(cls.text(battery_feed, battery_inputs), encoding="utf-8")
        return path

    #: The shipped one-day parameters, resolved from this file rather than from the working
    #: directory: the test suite is run from ``tests/`` in CI and from the repository root
    #: locally, so a relative path would find the file in only one of the two.
    SHIPPED_PARAMETERS: ClassVar[Path] = (
        Path(__file__).resolve().parents[1] / "simulation_parameters" / "one_day_15min_export.simulation.yaml"
    )

    @classmethod
    def parameters(cls, directory: Path) -> SimulationParameters:
        """One simulated day at a quarter-hour, writing into the test directory.

        Args:
            directory: The test's temporary directory.

        Returns:
            The parameters.
        """
        parameters = SimulationParameters.one_day_only(2021, 900)
        parameters.result_directory = str(directory / "results")
        return parameters


@pytest.mark.base
def test_a_controlled_battery_is_ranked_told_what_to_draw_and_simulated(tmp_path: Path) -> None:
    """Catches the dispatch back-channel existing on paper only.

    The wiring tests prove that a dispatch block grows an output; nothing else proves that the
    output reaches the participant and that the aggregator's weight-matched lookups find it at
    run time. If the back wire were missing, or the derived ports carried the wrong tags or
    weight, the battery would be ranked, never told anything, and the day would still simulate.
    """
    path = Household.write(tmp_path, Household.BATTERY_FEED_WITH_TARGET)
    parameters_path = Household.SHIPPED_PARAMETERS

    built = run_energy_system(path, parameters_path, result_directory=str(tmp_path / "results"))

    wires = {
        f"{wire.source_name}.{wire.source_output} -> {wire.target_name}.{wire.target_input}"
        for wire in built.wired.wires
    }
    assert "battery.AcBatteryPowerUsed -> ems.AcBatteryPowerUsedFrombattery" in wires
    assert "ems.DispatchTobattery_LoadingPowerInput -> battery.LoadingPowerInput" in wires
    ems = built.wired.component_of("ems")
    dispatch = next(port for port in ems.outputs if port.field_name == "DispatchTobattery_LoadingPowerInput")
    assert dispatch is not None
    resolved = dict(built.wired.resolved_feeds)["ems"]
    assert [connection.weight for connection in resolved if connection.dispatch is not None] == [6]
    assert (tmp_path / "results" / "finished.flag").is_file()
    assert list((tmp_path / "results").glob("*.csv")), "the run wrote no result table"


@pytest.mark.base
def test_a_controlled_battery_whose_signal_nobody_consumes_leaves_its_input_unfed(
    tmp_path: Path,
) -> None:
    """Catches a battery that is ranked and served but never told anything.

    ``dispatch: {}`` is legal — it records a signal — but the battery's power input is
    mandatory, so a file that stops there describes a battery that cannot work. The rejection
    has to name the battery and its input, because the author's mistake is on the aggregator's
    line, three entries away.
    """
    path = Household.write(tmp_path, Household.BATTERY_FEED_WITHOUT_TARGET)

    with pytest.raises(EnergySystemWiringError) as caught:
        build_energy_system(path, Household.parameters(tmp_path))

    message = str(caught.value)
    assert "battery" in message
    assert "LoadingPowerInput" in message


@pytest.mark.base
def test_an_author_may_not_wire_the_derived_dispatch_output_from_the_battery(
    tmp_path: Path,
) -> None:
    """Catches the derived port names leaking into hand-written files.

    The aggregator's outputs are named by a template the author never sees, so a wire that
    names one binds the file to an implementation detail; the rule is that the back-channel is
    written once, on the aggregator's feed. Both spellings at once would also feed one input
    twice.
    """
    path = Household.write(
        tmp_path,
        Household.BATTERY_FEED_WITH_TARGET,
        battery_inputs=Household.BATTERY_WIRE_ONTO_DERIVED_PORT,
    )

    with pytest.raises(EnergySystemWiringError) as caught:
        build_energy_system(path, Household.parameters(tmp_path))

    assert "DispatchTobattery_LoadingPowerInput" in str(caught.value)


class SignalCollisions:
    """Builds the aggregator and the participants the two ambiguity tests provoke by hand.

    Both conditions below need an aggregator whose published signals are arranged in a way no
    realistic file produces yet, so they are provoked on the resolver rather than through a
    document — the same route the port-name collision takes in the wiring tests. Sharing the
    construction here keeps the two tests about the rule and not about the fixture.
    """

    #: Weight the battery channel is exercised at, chosen because the energy management system
    #: publishes no signal of its own at it and the tests therefore control what is there.
    BATTERY_WEIGHT: ClassVar[int] = 6

    #: The PV peak power the batteries below are sized from. This file's batteries exist to be
    #: wired, not to store anything in particular, so the array is a round ten kilowatts.
    PV_PEAK_POWER_IN_WATT: ClassVar[float] = 10000.0

    #: The household's yearly electricity the battery capacity law reads, in kWh: 6,083.33 kWh
    #: gives a 10 kWh capacity at 0.6 of its mean daily use, below the PV cap.
    HOUSEHOLD_ELECTRICITY_CONSUMPTION_IN_KWH_PER_YEAR: ClassVar[float] = 6_083.333_333_333_333

    @classmethod
    def battery(cls, name: str) -> Battery:
        """Builds one battery participant.

        Args:
            name: Its instance name, which is also its key in the resolver's index.

        Returns:
            The battery.
        """
        return Battery(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 900),
            config=BatteryConfig.preset_sized_to_pv(name).resolve(
                SizingContext(
                    household_electricity_consumption_in_kwh_per_year=(
                        cls.HOUSEHOLD_ELECTRICITY_CONSUMPTION_IN_KWH_PER_YEAR
                    ),
                    pv_peak_power_in_watt=(cls.PV_PEAK_POWER_IN_WATT,),
                    technical_room_location=lt.InstallationLocation.UNHEATED_SPACE,
                )
            ),
        )

    @classmethod
    def ems(cls) -> L2GenericEnergyManagementSystem:
        """Builds the aggregator, carrying only the signals its own constructor publishes.

        Returns:
            The energy management system.
        """
        built: L2GenericEnergyManagementSystem = L2GenericEnergyManagementSystem(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, 900),
            config=EMSConfig.preset_optimize_own_consumption("ems"),
        )
        return built

    @classmethod
    def feed(cls, source: str) -> FeedRequest:
        """Builds the controlled battery feed both tests address at the aggregator.

        Args:
            source: Name of the battery the feed measures.

        Returns:
            The feed request, dispatching into the battery's own power input.
        """
        return FeedRequest(
            consumer="ems",
            source=source,
            output=Battery.AcBatteryPowerUsed,
            component_type=lt.ComponentType.BATTERY,
            flow_tags=(lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED,),
            weight=cls.BATTERY_WEIGHT,
            has_dispatch=True,
            dispatch_target_input="LoadingPowerInput",
        )


@pytest.mark.base
def test_two_participants_may_not_claim_one_control_signal() -> None:
    """Catches two ranked participants being steered through a single output.

    An aggregator finds a participant's signal by that participant's tags and weight, so two
    feeds agreeing on both describe two participants and one signal. Nothing about the port names
    would notice: the derived names differ, the file reads fine, and at run time the aggregator
    zips one participant list against a signal list of a different length, steering everything
    after the duplicate through somebody else's port while the numbers stay plausible. The
    rejection names the tags and the weight, because that pair is the whole of what collided.
    """
    resolver = DynamicConnectionResolver(
        {
            "battery": SignalCollisions.battery("battery"),
            "battery2": SignalCollisions.battery("battery2"),
            "ems": SignalCollisions.ems(),
        }
    )

    with pytest.raises(EnergySystemWiringError) as caught:
        resolver.resolve_target(
            "ems", [SignalCollisions.feed("battery"), SignalCollisions.feed("battery2")]
        )
        WiringRules.refuse(resolver.refusals)

    assert caught.value.error_id.value == "EF-2B"
    assert "ELECTRICITY_TARGET" in str(caught.value)
    assert f"weight {SignalCollisions.BATTERY_WEIGHT}" in str(caught.value)


@pytest.mark.base
def test_a_signal_the_aggregator_already_publishes_is_refused() -> None:
    """Catches a file quietly duplicating a signal the aggregator already has a port for.

    A dispatch block used to take such a port over instead of growing a second one, because an
    aggregator's constructor published a control output per participant class it declared a
    default feed for. None does any more (F-1): before resolution a component built from a file
    carries only its declared outputs, so a port answering a claim was grown outside the format
    and the run would end up with two ports for one signal, which the runtime's tag-and-weight
    lookup cannot tell apart. The refusal names the port so whoever grew it can be found.
    """
    ems = SignalCollisions.ems()
    ems.add_component_output(
        source_output_name="SignalOfSomebodyElse",
        source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
        source_component_class="SomeOtherParticipant",
        source_weight=SignalCollisions.BATTERY_WEIGHT,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="A signal the battery's feed must not collide with.",
    )
    resolver = DynamicConnectionResolver({"battery": SignalCollisions.battery("battery"), "ems": ems})

    with pytest.raises(EnergySystemWiringError) as caught:
        resolver.resolve_target("ems", [SignalCollisions.feed("battery")])
        WiringRules.refuse(resolver.refusals)

    assert caught.value.error_id.value == "EF-2B"
    assert "SignalOfSomebodyElse" in str(caught.value)
    assert "ELECTRICITY_TARGET" in str(caught.value)


@pytest.mark.base
def test_a_published_superset_of_a_claim_is_refused_instead_of_shadowed() -> None:
    """Catches a published port answering a claim it does not exactly match.

    The runtime lookup matches a signal by weight and tag *containment*, so a published port
    whose tags contain a claim's set at the same weight is found by that lookup alongside the
    port the claim creates, and the pairing lists come out one entry too long. Asking the
    question in the runtime's own terms is what makes the superset as refusable as the exact
    match, rather than something that slips past a stricter equality test.
    """
    ems = SignalCollisions.ems()
    ems.add_component_output(
        source_output_name="SupersetSignal",
        source_tags=[
            lt.ComponentType.BATTERY,
            lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED,
            lt.InandOutputType.ELECTRICITY_TARGET,
        ],
        source_component_class=None,
        source_weight=SignalCollisions.BATTERY_WEIGHT,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="a port carrying more tags than the claim, at the claim's weight",
    )
    resolver = DynamicConnectionResolver({"battery": SignalCollisions.battery("battery"), "ems": ems})

    with pytest.raises(EnergySystemWiringError) as caught:
        resolver.resolve_target("ems", [SignalCollisions.feed("battery")])
        WiringRules.refuse(resolver.refusals)

    assert caught.value.error_id.value == "EF-2B"
    assert "SupersetSignal" in str(caught.value)
    assert "containment" in str(caught.value)


class ControlledHousehold:
    """The household of :class:`Household` with the battery's L1 controller between the manager and the battery.

    The manager's feed on the battery names the controller as ``dispatch.target_component``, so its offer reaches the
    controller, and the battery reads its power command from the controller through a bare item.
    """

    #: The battery's controlled feed, whose dispatch feeds the controller's offer input.
    BATTERY_FEED_TO_CONTROLLER: ClassVar[str] = """      - from: battery.AcBatteryPowerUsed
        component_type: BATTERY
        tags: [ELECTRICITY_CONSUMPTION_EMS_CONTROLLED]
        weight: 6
        dispatch: {target_input: ElectricityOfferFromEMSInWatt, target_component: controller}
"""

    #: The battery's inputs and the controller entry, written where :meth:`Household.text` puts the battery's inputs.
    CONTROLLER: ClassVar[str] = """    inputs:
      - controller
  controller:
    class: hisim.components.controller_l1_battery.BatteryController
    preset: pass_through
"""

    #: The recorded two-battery demo, whose feeds name ``BatteryController1`` and ``BatteryController2``.
    TWO_BATTERY_DEMO: ClassVar[Path] = (
        Path(__file__).resolve().parents[1] / "energy_systems" / "dynamic_components.energy_system.yaml"
    )

    @classmethod
    def write(cls, directory: Path, battery_feed: str) -> Path:
        """Writes the household with the controller into a test directory.

        Args:
            directory: The test's temporary directory.
            battery_feed: The battery's item in the manager's ``inputs`` list.

        Returns:
            The path of the written file.
        """
        return Household.write(directory, battery_feed, battery_inputs=cls.CONTROLLER)


@pytest.mark.base
def test_the_manager_s_offer_reaches_the_battery_s_controller_and_the_controller_commands_the_battery(
    tmp_path: Path,
) -> None:
    """Catches ``dispatch.target_component`` wiring the back-channel anywhere but the named controller's input."""
    path = ControlledHousehold.write(tmp_path, ControlledHousehold.BATTERY_FEED_TO_CONTROLLER)

    built = build_energy_system(path, Household.parameters(tmp_path))

    wires = {
        f"{wire.source_name}.{wire.source_output} -> {wire.target_name}.{wire.target_input}"
        for wire in built.wired.wires
    }
    assert "ems.DispatchTobattery_ElectricityOfferFromEMSInWatt -> controller.ElectricityOfferFromEMSInWatt" in wires
    assert "controller.LoadingPowerSetpointInWatt -> battery.LoadingPowerInput" in wires


@pytest.mark.base
def test_a_chp_controller_no_manager_offers_to_is_refused_at_build(tmp_path: Path) -> None:
    """Catches a CHP that builds and idles a whole run because its controller is offered nothing.

    Like the battery's controller, the CHP controller's offer input is mandatory, so a feed with ``dispatch: {}``
    is refused at build time and the refusal names the controller's input where the missing wire would end.
    """
    text = ControlledHousehold.TWO_BATTERY_DEMO.read_text(encoding="utf-8")
    chp_feed = """      - from: CHP1.ElectricityOutput
        component_type: FUEL_CELL
        tags:
          - ELECTRICITY_CONSUMPTION_EMS_CONTROLLED
        weight: 3
        dispatch:
          target_input: ElectricityOfferFromEMSInWatt
          target_component: CHPController1
"""
    assert chp_feed in text
    text = text.replace(
        chp_feed,
        """      - from: CHP1.ElectricityOutput
        component_type: FUEL_CELL
        tags:
          - ELECTRICITY_CONSUMPTION_EMS_CONTROLLED
        weight: 3
        dispatch: {}
""",
        1,
    )
    path = tmp_path / "chp_without_offer.energy_system.yaml"
    path.write_text(text.replace("USE_LOCAL_LPG", "USE_PREDEFINED_PROFILE"), encoding="utf-8")

    with pytest.raises(EnergySystemWiringError) as caught:
        build_energy_system(path, Household.parameters(tmp_path))

    message = str(caught.value)
    assert "EF-31" in message
    assert "CHPController1.ElectricityOfferFromEMSInWatt" in message


@pytest.mark.base
def test_a_chp_without_its_controller_is_refused_at_build(tmp_path: Path) -> None:
    """Catches a CHP whose mandatory target is left unwired, which would idle for the whole run."""
    text = ControlledHousehold.TWO_BATTERY_DEMO.read_text(encoding="utf-8")
    entries = [
        """  CHPController1:
    class: hisim.components.controller_l1_chp.CHPController
    preset: pass_through
""",
        """  CHP1:
    class: hisim.components.advanced_fuel_cell.CHP
    preset: hydrogen
    inputs:
      - CHPController1
""",
        """      - from: CHP1.ElectricityOutput
        component_type: FUEL_CELL
        tags:
          - ELECTRICITY_CONSUMPTION_EMS_CONTROLLED
        weight: 3
        dispatch:
          target_input: ElectricityOfferFromEMSInWatt
          target_component: CHPController1
""",
    ]
    replacements = [
        "",
        """  CHP1:
    class: hisim.components.advanced_fuel_cell.CHP
    preset: hydrogen
""",
        """      - from: CHP1.ElectricityOutput
        component_type: FUEL_CELL
        tags:
          - ELECTRICITY_CONSUMPTION_EMS_CONTROLLED
        weight: 3
        dispatch: {}
""",
    ]
    for old, new in zip(entries, replacements):
        assert old in text
        text = text.replace(old, new, 1)
    path = tmp_path / "chp_without_controller.energy_system.yaml"
    path.write_text(text.replace("USE_LOCAL_LPG", "USE_PREDEFINED_PROFILE"), encoding="utf-8")

    with pytest.raises(EnergySystemWiringError) as caught:
        build_energy_system(path, Household.parameters(tmp_path))

    message = str(caught.value)
    assert "EF-31" in message
    assert "CHP1.ElectricityFromCHPTarget" in message


@pytest.mark.base
def test_a_battery_controller_no_manager_offers_to_is_refused_at_build(tmp_path: Path) -> None:
    """Catches a battery that builds and idles a whole run because its controller is offered nothing.

    The controller's offer input is mandatory, so a battery whose manager feed carries ``dispatch: {}`` is refused,
    as a battery with an unconnected power input was before the controller existed. The refusal names the
    controller's input, where the missing wire would end.
    """
    path = ControlledHousehold.write(tmp_path, Household.BATTERY_FEED_WITHOUT_TARGET)

    with pytest.raises(EnergySystemWiringError) as caught:
        build_energy_system(path, Household.parameters(tmp_path))

    assert "EF-31" in str(caught.value)
    assert "controller.ElectricityOfferFromEMSInWatt" in str(caught.value)


@pytest.mark.base
def test_a_dispatch_target_component_the_file_does_not_declare_is_refused(tmp_path: Path) -> None:
    """Catches a misspelt ``dispatch.target_component`` ending in a ``KeyError`` instead of a located refusal."""
    path = ControlledHousehold.write(
        tmp_path,
        ControlledHousehold.BATTERY_FEED_TO_CONTROLLER.replace("target_component: controller", "target_component: controler"),
    )

    with pytest.raises(EnergySystemWiringError) as caught:
        build_energy_system(path, Household.parameters(tmp_path))

    message = str(caught.value)
    assert "EF-29" in message
    assert "'controler'" in message
    assert "not a component of this energy system" in message


@pytest.mark.base
def test_two_swapped_dispatch_targets_are_refused(tmp_path: Path) -> None:
    """Catches each battery's controller acting on the offer the manager meant for the other battery.

    In the two-battery demo, swapping the two feeds' target components builds a system in which the manager ranks
    and books battery 1 while battery 2 acts on that offer. A target component must command the participant its
    feed measures, so both swapped feeds are refused, each naming its target.
    """
    text = ControlledHousehold.TWO_BATTERY_DEMO.read_text(encoding="utf-8")
    text = text.replace("target_component: BatteryController1", "target_component: SWAPPED")
    text = text.replace("target_component: BatteryController2", "target_component: BatteryController1")
    text = text.replace("target_component: SWAPPED", "target_component: BatteryController2")
    path = tmp_path / "two_batteries.energy_system.yaml"
    path.write_text(text.replace("USE_LOCAL_LPG", "USE_PREDEFINED_PROFILE"), encoding="utf-8")

    with pytest.raises(EnergySystemWiringError) as caught:
        build_energy_system(path, Household.parameters(tmp_path))

    message = str(caught.value)
    assert "EF-29" in message
    assert "'BatteryController2', which commands no input of 'Battery1'" in message
    assert "'BatteryController1', which commands no input of 'Battery2'" in message


@pytest.mark.base
def test_a_dispatch_specification_with_a_target_component_and_no_target_input_cannot_be_built() -> None:
    """Catches a pair-less dispatch built in code, which the emitter would write into a file the loader refuses."""
    assert DispatchSpec(target_input="ElectricityOfferFromEMSInWatt", target_component="controller").target_component == "controller"
    with pytest.raises(ValueError, match="needs a target_input"):
        DispatchSpec(target_component="controller")
