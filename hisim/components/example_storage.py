"""Example Storage."""

import copy
from dataclasses import dataclass
from typing import ClassVar

from dataclasses_json import dataclass_json

from hisim import loadtypes as lt
from hisim.component import ComponentInput, ComponentOutput, PhysicsComponent, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.simulationparameters import SimulationParameters


class ExampleStorageState:
    """A class to simulate the Example Storage State."""

    def __init__(self, min_val_in_kwh: float, max_val_in_kwh: float, fill_in_kwh: float) -> None:
        """Hold the storage's fill level between its floor and its capacity.

        Args:
            min_val_in_kwh: The fill level below which nothing can be withdrawn, in kWh.
            max_val_in_kwh: The capacity, the fill level above which nothing can be stored, in kWh.
            fill_in_kwh: The fill level the storage starts with, in kWh.

        Raises:
            ValueError: If the start fill lies outside the floor and the capacity.
        """
        if not min_val_in_kwh <= fill_in_kwh <= max_val_in_kwh:
            raise ValueError(
                f"The example storage's start fill, {fill_in_kwh} kWh, lies outside its floor, {min_val_in_kwh} kWh, "
                f"and its capacity, {max_val_in_kwh} kWh."
            )
        self.fill_in_kwh: float = fill_in_kwh
        self.max_val_in_kwh: float = max_val_in_kwh
        self.min_val_in_kwh: float = min_val_in_kwh

    def store(self, val_in_kwh: float) -> float:
        """Returns how much is put in the storage."""

        if self.fill_in_kwh + val_in_kwh < self.max_val_in_kwh:
            # fits completely
            self.fill_in_kwh += val_in_kwh
            return val_in_kwh
        if self.fill_in_kwh >= self.max_val_in_kwh:
            # full
            return 0
        if self.fill_in_kwh < self.max_val_in_kwh:
            # fits partially
            amount = self.max_val_in_kwh - self.fill_in_kwh
            self.fill_in_kwh += amount
            return amount
        raise ValueError("forgotten case")

    def withdraw(self, val_in_kwh: float) -> float:
        """Return how much is taken out of the storage, leaving its floor in place.

        Args:
            val_in_kwh: The requested withdrawal, in kWh.

        Returns:
            The amount actually withdrawn, in kWh; requests above the fill above the floor withdraw only what is
            available and leave the fill at min_val_in_kwh.

        Raises:
            ValueError: If the requested withdrawal is negative. NaN and infinity are caught by the check after the run.
        """
        if val_in_kwh < 0:
            raise ValueError(f"Withdrawal must be a non-negative amount in kWh, not {val_in_kwh}.")
        available_in_kwh = max(0.0, self.fill_in_kwh - self.min_val_in_kwh)
        amount_in_kwh = min(val_in_kwh, available_in_kwh)
        self.fill_in_kwh -= amount_in_kwh
        return amount_in_kwh


@dataclass_json
@dataclass
class SimpleStorageConfig(ConfigBase):
    """Configuration of the example storage: what it holds, in what unit, and how much of it.

    The component is a vessel with two ports and a fill level, indifferent to what it stores, so
    the medium is what distinguishes one instance from another. The one preset it ships::

        SimpleStorageConfig.preset_thermal("SimpleThermalStorage")

    is the 50 kWh warm-water store the example setups use, and ``thermal`` names the medium
    rather than the size: a store of another medium would be another preset, a store of another
    size overrides ``capacity_in_kwh``.
    """

    MAIN_CLASS = "hisim.components.example_storage.SimpleStorage"

    component_id: ComponentID
    #: Physical quantity the two ports and the fill level carry.
    loadtype: lt.LoadTypes = lt.LoadTypes.WARM_WATER
    #: Unit that quantity is in.
    unit: lt.Units = lt.Units.KWH
    #: How much the vessel holds, in the unit above. The fill level is capped at it and the
    #: percentage output is measured against it.
    capacity_in_kwh: float = 50

    @preset
    @classmethod
    def preset_thermal(cls, name: str) -> "SimpleStorageConfig":
        """The 50 kWh warm-water store of the example setups, on every field default.

        Args:
            name: Instance name of the storage in the simulation.

        Returns:
            The configuration, fully concrete -- the class has no sizable field.
        """
        return cls(component_id=ComponentID(name=name))


class SimpleStorage(PhysicsComponent):
    """A class to simulate the Simple Storage."""

    cost_relevance = CostRelevance.FREE_OF_COST

    #: Why this component declares no energy port; the balance lists it as exempt and never draws it
    #: (:attr:`hisim.component.Component.ENERGY_PORTS_EXEMPT_BECAUSE`).
    ENERGY_PORTS_EXEMPT_BECAUSE = (
        "a teaching example: its load type and unit are configurable, so its fill carries no fixed carrier "
        "the balance could book"
    )

    #: The share of the usable range, from the floor to the capacity, that the storage holds before the first step,
    #: dimensionless between 0 and 1: a half-full storage, which can take a charge and give one from the first step,
    #: rather than an empty or a full one, as the hydrogen tank's fraction
    #: (:attr:`hisim.components.generic_electrolyzer_and_h2_storage.HydrogenStorage.INITIAL_FILL_FRACTION`). The
    #: example storage's floor is :attr:`FLOOR_IN_KWH`, so the 50 kWh preset storage starts with 25 kWh.
    INITIAL_FILL_FRACTION: ClassVar[float] = 0.5

    #: The fill level below which nothing can be withdrawn, in kWh: the example storage can be emptied completely.
    FLOOR_IN_KWH: ClassVar[float] = 0.0

    ChargingAmount: str = "ChargingAmount"
    DischargingAmount: str = "DischargingAmount"
    ActualStorageDelta: str = "ActualStorageDelta"
    CurrentFillLevel: str = "CurrentFillLevelAbsolute"
    CurrentFillLevelPercent: str = "CurrentFillLevelPercent"

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: SimpleStorageConfig,
        my_display_config: DisplayConfig | None = None,
    ) -> None:
        """Constructs all the neccessary attributes for the SimpleStorage object."""
        if my_display_config is None:
            my_display_config = DisplayConfig()
        self.simplestorageconfig: SimpleStorageConfig = config
        self.my_simulation_parameters: SimulationParameters = my_simulation_parameters
        self.config: SimpleStorageConfig = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )
        # Initialized variables
        self.state: ExampleStorageState = ExampleStorageState(
            min_val_in_kwh=self.FLOOR_IN_KWH,
            max_val_in_kwh=self.simplestorageconfig.capacity_in_kwh,
            fill_in_kwh=self.FLOOR_IN_KWH
            + self.INITIAL_FILL_FRACTION * (self.simplestorageconfig.capacity_in_kwh - self.FLOOR_IN_KWH),
        )
        self.capacity_in_kwh: float = self.simplestorageconfig.capacity_in_kwh
        self.previous_state: ExampleStorageState = copy.copy(self.state)

        self.charging_input: ComponentInput = self.add_input(
            self.component_name,
            SimpleStorage.ChargingAmount,
            self.simplestorageconfig.loadtype,
            self.simplestorageconfig.unit,
            True,
        )
        self.discharging_input: ComponentInput = self.add_input(
            self.component_name,
            SimpleStorage.DischargingAmount,
            self.simplestorageconfig.loadtype,
            self.simplestorageconfig.unit,
            True,
        )
        self.actual_delta: ComponentOutput = self.add_output(
            self.component_name,
            SimpleStorage.ActualStorageDelta,
            self.simplestorageconfig.loadtype,
            self.simplestorageconfig.unit,
            output_description="Actual Storage Delta",
        )
        self.current_fill: ComponentOutput = self.add_output(
            self.component_name,
            SimpleStorage.CurrentFillLevel,
            self.simplestorageconfig.loadtype,
            self.simplestorageconfig.unit,
            output_description="Current Fill Level",
            aggregation=lt.OutputAggregation.MEAN,
        )
        self.current_fill_percent: ComponentOutput = self.add_output(
            self.component_name,
            SimpleStorage.CurrentFillLevelPercent,
            self.simplestorageconfig.loadtype,
            lt.Units.PERCENT,
            output_description="The fill level as a percentage of the capacity, from 0 (empty) to 100 (full).",
        )

    def i_save_state(self) -> None:
        """Saves the current state of the storage."""
        self.previous_state = copy.copy(self.state)

    def i_restore_state(self) -> None:
        """Restores the previous state of the storage."""
        self.state = copy.copy(self.previous_state)

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Simulates the storage."""

        charging_in_kwh = stsv.get_input_value(self.charging_input)
        discharging_in_kwh = stsv.get_input_value(self.discharging_input)
        if charging_in_kwh < 0:
            raise ValueError("trying to charge with negative amount" + str(charging_in_kwh))
        if discharging_in_kwh > 0:
            raise ValueError("trying to discharge with positive amount: " + str(discharging_in_kwh))
        charging_delta_in_kwh = self.state.store(charging_in_kwh)
        discharging_delta_in_kwh = self.state.withdraw(discharging_in_kwh * -1) * -1
        actual_delta_in_kwh = charging_delta_in_kwh + discharging_delta_in_kwh
        stsv.set_output_value(self.actual_delta, actual_delta_in_kwh)
        stsv.set_output_value(self.current_fill, self.state.fill_in_kwh)
        fill_level_in_percent = 100.0 * self.state.fill_in_kwh / self.capacity_in_kwh
        stsv.set_output_value(self.current_fill_percent, fill_level_in_percent)
