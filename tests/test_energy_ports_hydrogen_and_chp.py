"""The hydrogen components, both CHPs and the transformer declare their energy ports, and one step of each books them.

Complete Sankey spec, PR 5c: the electrolyzers, the hydrogen tank, the fuel cell, the two CHPs and the transformer and
rectifier state the energy they take, give, lose and store as energy ports. Hydrogen and the CHPs' fuel count by the
fuel's lower heating value; where they hand hydrogen over as a mass flow, the port sits on that channel in kg/s (the
owner's decision of 2026-10-28 on hisim-m4tx): the advanced electrolyzer's ``HydrogenOutput``, the electrolyzer's and
the fuel cell's ``CurrentHydrogenFlowRate``, the tank's input ``ChargingHydrogenAmount`` and the modulating CHP's
``GasDemandReal``. Most of these components are run by no setup, so each is driven here for one step with fake inputs,
and its ports, on outputs and on inputs, are summed:
consumption minus production, losses and stored change must be zero, as the energy balance requires in every step of
a run. ``tests/test_energy_balance_hydrogen.py`` runs the two setups that use some of them.

The advanced electrolyzer does not close: its supplier's hydrogen rates give more hydrogen than the electricity it
uses (bead hisim-advanced-electrolyzer-energy-ws1d), so it is checked here for its ports only. The tank closes in the
steps tested here; two branches that drop hydrogen without releasing it, and hydrogen offered beyond what it can store,
are bead hisim-hydrogen-tank-drops-hn7k.
"""

import dataclasses
from typing import Callable, Dict, Optional, Tuple

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.component import Component
from hisim.components.advanced_fuel_cell import CHP, CHPConfig, CHPOperatingMode
from hisim.components.generic_chp.chp import CHPConfig as SimpleCHPConfig, SimpleCHP
from hisim.components.generic_electrolyzer_and_h2_storage import (
    AdvancedElectrolyzer,
    ElectrolyzerWithHydrogenStorageConfig,
    ElectrolyzerWithStorageConfig,
    HydrogenStorage,
)
from hisim.components.generic_electrolyzer_h2 import Electrolyzer, ElectrolyzerConfig
from hisim.components.generic_fuel_cell import FuelCell, FuelCellConfig
from hisim.components.transformer_rectifier import Transformer, TransformerConfig
from hisim.config import ComponentID, SizingContext
from hisim.contracts.energy_ports import EnergyPort
from hisim.physics_constants import PhysicsConfig
from hisim.postprocessing.energy_balance.ports import Peer, PeerKind, Wiring
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class OneStep:
    """One step of a component whose every input reads a fake source, and the energy ports it publishes."""

    #: The step's duration, in s.
    SECONDS_PER_TIMESTEP: int = 900
    #: Joules per kilowatt hour, to turn a step's kWh into a mean power.
    JOULES_PER_KILOWATT_HOUR: float = 3.6e6

    def __init__(self, component: Component) -> None:
        """Give every input of ``component`` a fake source and index all outputs for one step's values.

        Args:
            component: A component built with :meth:`parameters`.
        """
        self.component = component
        component.i_prepare_simulation()
        self.sources: Dict[str, cp.ComponentOutput] = {}
        for component_input in component.inputs:
            source = cp.ComponentOutput(
                "FakeSource",
                component_input.field_name,
                component_input.loadtype,
                component_input.unit,
                component_id=ComponentID("FakeSource"),
            )
            component_input.source_output = source
            self.sources[component_input.field_name] = source
        fft.add_global_index_of_components([component, *self.sources.values()])

    @classmethod
    def parameters(cls) -> SimulationParameters:
        """One day at :attr:`SECONDS_PER_TIMESTEP`, the parameters every component here is built with."""
        return SimulationParameters.one_day_only(2021, cls.SECONDS_PER_TIMESTEP)

    def run(self, inputs: Dict[str, float], timestep: int = 0) -> Dict[str, float]:
        """Simulate one step with the given input values and return every output of the component by name.

        Args:
            inputs: The value of each input by its name, in the input's unit; an input not named reads 0.
            timestep: The step's index.

        Returns:
            The component's outputs, in their own units.
        """
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([self.component, *self.sources.values()]))
        for name, value in inputs.items():
            stsv.values[self.sources[name].global_index] = value
        self.component.i_simulate(timestep, stsv, False)
        return {output.field_name: stsv.values[output.global_index] for output in self.component.outputs}

    def ports(self) -> Dict[str, Tuple[lt.EnergyRole, lt.EnergyBalanceCarrier]]:
        """The component's energy ports on its outputs as ``output -> (role, carrier)``."""
        return {output.field_name: (output.energy_port.role, output.energy_port.carrier) for output in self.component.outputs if output.energy_port is not None}

    def input_ports(self) -> Dict[str, Tuple[lt.EnergyRole, lt.EnergyBalanceCarrier]]:
        """The component's energy ports on its inputs as ``input -> (role, carrier)``."""
        return {
            component_input.field_name: (component_input.energy_port.role, component_input.energy_port.carrier)
            for component_input in self.component.inputs
            if component_input.energy_port is not None
        }

    def residual_in_watt(self, values: Dict[str, float], inputs: Optional[Dict[str, float]] = None) -> float:
        """The component's balance over the step from its ports, as a mean power in W.

        Consumption minus production, losses and stored change, each port converted from its unit as the energy
        balance converts it (:meth:`hisim.contracts.energy_ports.EnergyPort.kilowatt_hours_per_step`). An input port books the
        value its fake source gave it in ``inputs``, as the balance books the column of the output an input reads.

        Args:
            values: The component's outputs of the step, by name.
            inputs: The step's input values, by name, as given to :meth:`run`; an input not named read 0.
        """
        sign_of_role = {
            lt.EnergyRole.CONSUMPTION: 1.0,
            lt.EnergyRole.PRODUCTION: -1.0,
            lt.EnergyRole.LOSS: -1.0,
            lt.EnergyRole.STORED_CHANGE: -1.0,
        }
        channels = [(output.energy_port, output.unit, values[output.field_name]) for output in self.component.outputs if output.energy_port is not None]
        channels += [
            (component_input.energy_port, component_input.unit, (inputs or {}).get(component_input.field_name, 0.0))
            for component_input in self.component.inputs
            if component_input.energy_port is not None
        ]
        residual_in_kilowatt_hour = sum(
            sign_of_role[port.role] * value * EnergyPort.kilowatt_hours_per_step(unit, self.SECONDS_PER_TIMESTEP, port.carrier)
            for port, unit, value in channels
        )
        return residual_in_kilowatt_hour * self.JOULES_PER_KILOWATT_HOUR / self.SECONDS_PER_TIMESTEP


def hydrogen_lower_heating_value_in_joule_per_kg() -> float:
    """The lower heating value of hydrogen every hydrogen port counts by, in J/kg."""
    return PhysicsConfig.get_properties_for_energy_carrier(lt.LoadTypes.GREEN_HYDROGEN).lower_heating_value_in_joule_per_kg


@pytest.mark.parametrize(
    "received_carrier", [lt.EnergyBalanceCarrier.ELECTRICITY, lt.EnergyBalanceCarrier.WIND_ELECTRICITY]
)
def test_the_transformer_receives_delivers_and_loses_electricity(received_carrier: lt.EnergyBalanceCarrier) -> None:
    """Within its rating, 1000 kW received at 95 % are 950 kW delivered and 50 kW lost; beyond it, the rest is curtailed.

    The standard unit is rated 1000 kW: offered 2000 kW, it receives 1052.6 kW and curtails the other 947.4 kW, which
    no port books. Both steps close, whichever carrier the unit receives. Catches the received power booked as
    production, a loss with the wrong sign, a unit that delivers more than its rating, and a curtailment booked.
    """
    config = TransformerConfig.preset_standard("Transformer")
    config.received_carrier = received_carrier
    step = OneStep(Transformer(OneStep.parameters(), config))
    assert step.ports() == {
        Transformer.ElectricityDeliveredInWatt: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        Transformer.ElectricityReceivedInWatt: (lt.EnergyRole.CONSUMPTION, received_carrier),
        Transformer.ConversionLossInWatt: (lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
    }
    values = step.run({Transformer.TransformerInput: 1000.0})
    assert values[Transformer.ElectricityDeliveredInWatt] == pytest.approx(950_000.0, rel=1e-12)
    assert values[Transformer.ElectricityReceivedInWatt] == 1_000_000.0
    assert values[Transformer.ConversionLossInWatt] == pytest.approx(50_000.0, rel=1e-12)
    assert values[Transformer.CurtailedInputInWatt] == 0.0
    assert step.residual_in_watt(values) == pytest.approx(0.0, abs=1e-9)
    values = step.run({Transformer.TransformerInput: 2000.0})
    assert values[Transformer.ElectricityDeliveredInWatt] == pytest.approx(1_000_000.0, rel=1e-12)
    assert values[Transformer.ElectricityReceivedInWatt] == pytest.approx(1_000_000.0 / 0.95, rel=1e-12)
    assert values[Transformer.CurtailedInputInWatt] == pytest.approx(2_000_000.0 - 1_000_000.0 / 0.95, rel=1e-12)
    assert step.residual_in_watt(values) == pytest.approx(0.0, abs=1e-9)


def test_the_electrolyzer_turns_electricity_into_hydrogen_and_loses_the_rest() -> None:
    """A running step books its load as electricity in, its hydrogen mass flow in kg/s out, and the rest as loss.

    The production rates are computed in kg/h and published in kg/s, so the step's flow times the step is the
    hydrogen the electrolyzer adds to its total in kg, and the oxygen and water flows keep their stoichiometric ratio
    to it. Catches a rate in kg/h published as kg/s (3600 times too much hydrogen, a negative loss), and a loss that
    does not close the step.
    """
    config = ElectrolyzerConfig.for_device("Electrolyzer", electrolyzer_name="HTecME450")
    step = OneStep(Electrolyzer(OneStep.parameters(), config))
    assert step.ports() == {
        Electrolyzer.CurrentLoad: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        Electrolyzer.CurrentHydrogenFlowRate: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.HYDROGEN),
        Electrolyzer.ConversionLossInWatt: (lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
    }
    assert "HydrogenProductionInWatt" not in {output.field_name for output in step.component.outputs}
    values = step.run({Electrolyzer.LoadInput: config.nom_load, Electrolyzer.InputState: 1.0})
    hydrogen_in_kilogram_per_second = values[Electrolyzer.CurrentHydrogenFlowRate]
    assert hydrogen_in_kilogram_per_second * OneStep.SECONDS_PER_TIMESTEP == pytest.approx(
        values[Electrolyzer.TotalHydrogenProduced], rel=1e-12
    )
    oxygen_in_kilogram_per_second = values[Electrolyzer.CurrentOxygenFlowRate]
    assert oxygen_in_kilogram_per_second * OneStep.SECONDS_PER_TIMESTEP == pytest.approx(
        values[Electrolyzer.TotalOxygenProduced], rel=1e-12
    )
    water_in_kilogram_per_second = values[Electrolyzer.CurrentWaterFlowRate]
    assert water_in_kilogram_per_second * OneStep.SECONDS_PER_TIMESTEP == pytest.approx(
        values[Electrolyzer.TotalWaterDemand], rel=1e-12
    )
    assert oxygen_in_kilogram_per_second / hydrogen_in_kilogram_per_second == pytest.approx(
        0.5 * 31.9988 / 2.01588, rel=1e-12
    )
    assert water_in_kilogram_per_second / hydrogen_in_kilogram_per_second == pytest.approx(
        18.01528 / 2.01588, rel=1e-12
    )
    hydrogen_in_watt = hydrogen_in_kilogram_per_second * hydrogen_lower_heating_value_in_joule_per_kg()
    assert 0.4 < hydrogen_in_watt / values[Electrolyzer.CurrentLoad] < 0.8
    assert values[Electrolyzer.ConversionLossInWatt] == pytest.approx(values[Electrolyzer.CurrentLoad] - hydrogen_in_watt, rel=1e-12)
    assert step.residual_in_watt(values) == pytest.approx(0.0, abs=1e-6)


def test_the_fuel_cell_turns_hydrogen_into_electricity_and_loses_the_rest() -> None:
    """A running step books its hydrogen mass flow in kg/s in, its power out, and the difference as loss.

    The consumption rates are computed in kg/h and published in kg/s, so the step's flow times the step is the
    hydrogen the cell consumes in kg, and the oxygen and water flows keep their stoichiometric ratio to it. The cell
    is the 10 kW Nedstack stack of ``tests/test_generic_fuel_cell.py``: the preset's 100 kW cell cannot simulate a
    step. Catches a rate in kg/h published as kg/s (a negative loss), the
    hydrogen port left on a W copy and a loss that does not close the step.
    """
    config = FuelCellConfig(
        component_id=ComponentID(name="FuelCell"),
        nom_output_in_kilowatt=10.3,
        max_output_in_kilowatt=8.81,
        min_output_in_kilowatt=0.0,
        nom_h2_flow_rate_in_m3_per_h=0.647,
        faraday_eff=0.98,
        i_cell_nom_in_ampere_per_cm2=0.7,
    )
    step = OneStep(FuelCell(OneStep.parameters(), config))
    assert step.ports() == {
        FuelCell.PowerOutput: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        FuelCell.CurrentHydrogenFlowRate: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.HYDROGEN),
        FuelCell.ConversionLossInWatt: (lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.HYDROGEN),
    }
    assert "HydrogenConsumptionInWatt" not in {output.field_name for output in step.component.outputs}
    values = step.run({FuelCell.DemandProfile: 7.6, FuelCell.ControlSignal: 1.0})
    hydrogen_in_kilogram_per_second = values[FuelCell.CurrentHydrogenFlowRate]
    # Absolute check from the class docstring's hand calculation: 7.6 kW demand draws 0.6247 kg/h,
    # i.e. 0.6247 / 3600 = 1.735e-4 kg/s, which at the lower heating value is 20.82 kW.
    assert hydrogen_in_kilogram_per_second == pytest.approx(0.6247 / 3600, rel=1e-4)
    assert hydrogen_in_kilogram_per_second * hydrogen_lower_heating_value_in_joule_per_kg() == pytest.approx(
        20_820, rel=5e-4
    )
    assert hydrogen_in_kilogram_per_second * OneStep.SECONDS_PER_TIMESTEP == pytest.approx(
        values[FuelCell.TotalHydrogenConsumed], rel=1e-12
    )
    oxygen_in_kilogram_per_second = values[FuelCell.CurrentOxygenFlowRate]
    assert oxygen_in_kilogram_per_second * OneStep.SECONDS_PER_TIMESTEP == pytest.approx(
        values[FuelCell.TotalOxygenConsumed], rel=1e-12
    )
    water_in_kilogram_per_second = values[FuelCell.CurrentWaterFlowRate]
    assert water_in_kilogram_per_second * OneStep.SECONDS_PER_TIMESTEP == pytest.approx(
        values[FuelCell.TotalWaterProduced], rel=1e-12
    )
    assert oxygen_in_kilogram_per_second / hydrogen_in_kilogram_per_second == pytest.approx(
        0.5 * 31.9988 / 2.01588, rel=1e-12
    )
    assert water_in_kilogram_per_second / hydrogen_in_kilogram_per_second == pytest.approx(
        18.01528 / 2.01588, rel=1e-12
    )
    hydrogen_in_watt = hydrogen_in_kilogram_per_second * hydrogen_lower_heating_value_in_joule_per_kg()
    assert values[FuelCell.PowerOutput] == pytest.approx(7600.0, rel=1e-12)
    assert values[FuelCell.ConversionLossInWatt] == pytest.approx(
        hydrogen_in_watt - values[FuelCell.PowerOutput], rel=1e-12
    )
    assert values[FuelCell.ConversionLossInWatt] > 0.0
    assert step.residual_in_watt(values) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize(
    ("gas_type", "fuel_carrier"),
    [(lt.LoadTypes.GREEN_HYDROGEN, lt.EnergyBalanceCarrier.HYDROGEN), (lt.LoadTypes.GAS, lt.EnergyBalanceCarrier.NATURAL_GAS)],
)
def test_the_modulating_chp_burns_its_fuel_into_electricity_heat_and_loss(gas_type: lt.LoadTypes, fuel_carrier: lt.EnergyBalanceCarrier) -> None:
    """At full load the hydrogen preset burns 7,368 W for 3,000 W of electricity and 4,000 W of heat, losing 368 W.

    The fuel port's carrier follows the configured gas, and it sits on the mass flow the CHP draws, ``GasDemandReal`` in
    kg/s. Catches a fuel port of the wrong carrier, a fuel counted by another heating value than the one the CHP
    draws its mass flow by, and a loss that does not close the step.
    """
    config = dataclasses.replace(CHPConfig.preset_hydrogen("CHP"), gas_type=gas_type, operating_mode=CHPOperatingMode.HEAT)
    step = OneStep(CHP(OneStep.parameters(), config))
    assert step.ports() == {
        CHP.ElectricityOutput: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        CHP.ThermalOutputPower: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        CHP.GasDemandReal: (lt.EnergyRole.CONSUMPTION, fuel_carrier),
        CHP.ConversionLossInWatt: (lt.EnergyRole.LOSS, fuel_carrier),
    }
    values = step.run({CHP.ControlSignal: 1.0, CHP.MassflowInputTemperature: 40.0}, timestep=100)
    assert values[CHP.ElectricityOutput] == pytest.approx(3000.0, rel=1e-12)
    assert values[CHP.ThermalOutputPower] == pytest.approx(4000.0, rel=1e-9)
    assert values[CHP.GasDemandReal] * EnergyPort.lower_heating_value_in_joule_per_kg(fuel_carrier) == pytest.approx(7000.0 / 0.95, rel=1e-9)
    assert values[CHP.ConversionLossInWatt] == pytest.approx(7000.0 / 0.95 - 7000.0, rel=1e-9)
    assert step.residual_in_watt(values) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize(
    ("preset", "fuel_carrier"),
    [(SimpleCHPConfig.preset_gas, lt.EnergyBalanceCarrier.NATURAL_GAS), (SimpleCHPConfig.preset_hydrogen, lt.EnergyBalanceCarrier.HYDROGEN)],
)
@pytest.mark.parametrize("heating_mode", [0.0, 1.0])
def test_the_simple_chp_burns_its_fuel_into_electricity_heat_and_loss(
    preset: Callable[[str], SimpleCHPConfig], fuel_carrier: lt.EnergyBalanceCarrier, heating_mode: float
) -> None:
    """While it runs, the fuel power of its configuration goes to electricity, one of the two heats and the loss.

    For example, the gas preset at 500 W of heat burns 1,000 W for 330 W of electricity and loses 170 W; switched
    off it books nothing. The fuel port sits on ``FuelDelivered``, the hydrogen flow in kg/s counted by its lower
    heating value and the gas energy in Wh, so one step's hydrogen times the lower heating value is the configured
    fuel power. Catches the fuel port left on a W copy, hydrogen converted with the higher heating value, a heat
    port of the wrong carrier and a loss that does not close the step.
    """
    config = preset("CHP").resolve(SizingContext())
    step = OneStep(SimpleCHP(OneStep.parameters(), config))
    assert step.ports() == {
        SimpleCHP.ThermalPowerOutputBuilding: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        SimpleCHP.ThermalPowerOutputDHW: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT),
        SimpleCHP.ElectricityOutput: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        SimpleCHP.FuelDelivered: (lt.EnergyRole.CONSUMPTION, fuel_carrier),
        SimpleCHP.ConversionLossInWatt: (lt.EnergyRole.LOSS, fuel_carrier),
    }
    values = step.run({SimpleCHP.CHPControllerOnOffSignal: 1.0, SimpleCHP.CHPControllerHeatingModeSignal: heating_mode})
    assert values[SimpleCHP.ConversionLossInWatt] > 0.0
    assert step.residual_in_watt(values) == pytest.approx(0.0, abs=1e-9)
    if fuel_carrier == lt.EnergyBalanceCarrier.HYDROGEN:
        fuel_in_watt = values[SimpleCHP.FuelDelivered] * hydrogen_lower_heating_value_in_joule_per_kg()
        assert fuel_in_watt == pytest.approx(config.p_fuel, rel=1e-12)
    else:
        assert fuel_carrier == lt.EnergyBalanceCarrier.NATURAL_GAS
        assert values[SimpleCHP.FuelDelivered] * 3600.0 / OneStep.SECONDS_PER_TIMESTEP == pytest.approx(
            config.p_fuel, rel=1e-12
        )
        assert values[SimpleCHP.ConversionLossInWatt] == pytest.approx(170.0, rel=1e-12)
    switched_off = step.run({SimpleCHP.CHPControllerOnOffSignal: 0.0, SimpleCHP.CHPControllerHeatingModeSignal: heating_mode})
    assert all(switched_off[name] == 0.0 for name in step.ports())


def test_the_advanced_electrolyzer_declares_its_electricity_hydrogen_and_waste_heat() -> None:
    """The electricity it uses, the hydrogen it produces by its heating value and its stated waste heat are its ports.

    The hydrogen port sits on the mass flow it hands a tank, ``HydrogenOutput`` in kg/s. The three do not close (bead
    hisim-advanced-electrolyzer-energy-ws1d), so only the ports and the step's residual of that bead are checked.
    Catches the hydrogen port moved off the wire a tank reads, and the electricity offered booked instead of the
    electricity used.
    """
    step = OneStep(AdvancedElectrolyzer(OneStep.parameters(), ElectrolyzerWithStorageConfig.preset_standard("Electrolyzer")))
    assert step.ports() == {
        AdvancedElectrolyzer.ElectricityRealNeeded: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        AdvancedElectrolyzer.EnergyLosses: (lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
        AdvancedElectrolyzer.HydrogenOutput: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.HYDROGEN),
    }
    assert not step.input_ports()
    values = step.run({AdvancedElectrolyzer.ElectricityInput: 3000.0})
    assert values[AdvancedElectrolyzer.ElectricityRealNeeded] == 2400.0
    hydrogen_in_watt = values[AdvancedElectrolyzer.HydrogenOutput] * hydrogen_lower_heating_value_in_joule_per_kg()
    assert step.residual_in_watt(values) == pytest.approx(2400.0 - hydrogen_in_watt - 400.0, rel=1e-9)
    assert step.residual_in_watt(values) == pytest.approx(-12976.4, abs=0.1)


class TankSteps:
    """Steps of the 500 kg preset tank, half full, with a daily loss so that its loss port carries energy."""

    #: The tank's daily loss share, in percent: enough to make its loss port carry energy.
    LOSS_FACTOR_PER_DAY_IN_PERCENT: float = 1.0

    @classmethod
    def build(cls) -> OneStep:
        """The tank, ready for one step at a time."""
        config = ElectrolyzerWithHydrogenStorageConfig.preset_standard("HydrogenStorage")
        config.loss_factor_per_day = cls.LOSS_FACTOR_PER_DAY_IN_PERCENT
        config.energy_for_charge = 1.0
        return OneStep(HydrogenStorage(OneStep.parameters(), config))

    @staticmethod
    def kilograms_per_second(kilograms_per_hour: float) -> float:
        """A hydrogen rate in kg/s from kg/h."""
        return kilograms_per_hour / 3600.0


def test_the_hydrogen_tank_declares_hydrogen_in_out_lost_and_stored_and_its_compression() -> None:
    """The tank's ports: hydrogen stored, released, lost and the change of its fill; compression electricity in and lost.

    The hydrogen it is offered is booked on the input that reads it, ``ChargingHydrogenAmount`` in kg/s; the hydrogen it
    hands on is a W output, because the consumer's wire to the tank carries what the consumer asks for. Catches a
    storage change taken from the step's own flows instead of the fill it carries into the next step, and the
    received hydrogen booked on an output nobody reads.
    """
    step = TankSteps.build()
    assert step.ports() == {
        HydrogenStorage.HydrogenStorageEnergyDemand: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        HydrogenStorage.CompressionLossInWatt: (lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
        HydrogenStorage.HydrogenReleasedInWatt: (lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.HYDROGEN),
        HydrogenStorage.HydrogenLossInWatt: (lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.HYDROGEN),
        HydrogenStorage.StoredEnergyIncreaseInWattHour: (lt.EnergyRole.STORED_CHANGE, lt.EnergyBalanceCarrier.HYDROGEN),
    }
    assert step.input_ports() == {HydrogenStorage.ChargingHydrogenAmount: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.HYDROGEN)}


@pytest.mark.parametrize(("charging_in_kg_per_h", "discharging_in_kg_per_h"), [(1.0, 0.0), (0.0, 1.5), (1.5, 0.5), (0.0, 0.0)])
def test_a_step_of_the_hydrogen_tank_closes(charging_in_kg_per_h: float, discharging_in_kg_per_h: float) -> None:
    """Charging, discharging, both at once, and idle: received, handed on and lost hydrogen add up to the fill's change.

    Hydrogen offered and asked for in the same step passes straight through: it is received on the input and handed
    on, and only the difference reaches the fill. Catches the stored change or a flow converted with a different
    heating value or step length than the others, a loss that leaves the fill without being booked, and hydrogen
    that passes through booked on one side only.
    """
    step = TankSteps.build()
    inputs = {
        HydrogenStorage.ChargingHydrogenAmount: TankSteps.kilograms_per_second(charging_in_kg_per_h),
        HydrogenStorage.DischargingHydrogenAmountTarget: TankSteps.kilograms_per_second(discharging_in_kg_per_h),
    }
    values = step.run(inputs)
    assert values[HydrogenStorage.HydrogenLossInWatt] > 0.0
    assert step.residual_in_watt(values, inputs) == pytest.approx(0.0, abs=1e-6)
    released_in_watt = TankSteps.kilograms_per_second(discharging_in_kg_per_h) * hydrogen_lower_heating_value_in_joule_per_kg()
    assert values[HydrogenStorage.HydrogenReleasedInWatt] == pytest.approx(released_in_watt, rel=1e-12)
    assert values[HydrogenStorage.CompressionLossInWatt] == values[HydrogenStorage.HydrogenStorageEnergyDemand]


def test_hydrogen_offered_beyond_the_tank_s_charging_rate_is_received_and_not_stored() -> None:
    """3 kg/h offered at a charging rate of 2 kg/h: the 1 kg/h above the rate is on no port, and the step does not close.

    The tank books what reaches it through the wire; what it refuses stays with the offerer, which reads
    ``HydrogenNotStored``, while an electrolyzer still publishes its full production (beads
    hisim-hydrogen-tank-drops-hn7k and hisim-advanced-electrolyzer-energy-ws1d). Catches a tank whose received
    hydrogen silently follows what it stores, which would hide the hydrogen lost between offerer and tank.
    """
    step = TankSteps.build()
    inputs = {HydrogenStorage.ChargingHydrogenAmount: TankSteps.kilograms_per_second(3.0)}
    values = step.run(inputs)
    refused_in_watt = TankSteps.kilograms_per_second(1.0) * hydrogen_lower_heating_value_in_joule_per_kg()
    assert values[HydrogenStorage.HydrogenNotStored] == pytest.approx(0.25, rel=1e-12)
    assert step.residual_in_watt(values, inputs) == pytest.approx(refused_in_watt, rel=1e-9)


def test_a_tank_reading_the_advanced_electrolyzer_s_hydrogen_links_to_it_through_that_wire() -> None:
    """Wired as the component intends, ``HydrogenOutput`` into ``ChargingHydrogenAmount``, the two ports are one transfer.

    The electrolyzer's port finds the tank that reads it, the tank's input port the electrolyzer, and the build's
    wiring rules accept the pair. Catches a hydrogen port on a W copy nobody reads, which left the electrolyzer's
    hydrogen unlinked and the transfer unchecked (hisim-m4tx).
    """
    electrolyzer = AdvancedElectrolyzer(OneStep.parameters(), ElectrolyzerWithStorageConfig.preset_standard("Electrolyzer"))
    tank = TankSteps.build().component
    assert isinstance(tank, HydrogenStorage)
    tank.charging_hydrogen.src_object_name = electrolyzer.component_name
    tank.charging_hydrogen.src_field_name = AdvancedElectrolyzer.HydrogenOutput
    fft.EnergyPortRules.refuse_a_broken_wiring([electrolyzer, tank])
    wiring = Wiring([electrolyzer, tank])
    output_port = electrolyzer.hydrogen_output_channel.energy_port
    input_port = tank.charging_hydrogen.energy_port
    assert output_port is not None and input_port is not None and output_port.pairs_with(input_port)
    assert wiring.peer_of(electrolyzer.component_name, AdvancedElectrolyzer.HydrogenOutput, output_port) == Peer(
        PeerKind.COMPONENT, tank.component_name
    )
    assert wiring.input_peer(electrolyzer.component_name, input_port) == Peer(PeerKind.COMPONENT, electrolyzer.component_name)
