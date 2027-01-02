"""Green hydrogen electrolyzer."""

import difflib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Sequence, Tuple

import numpy as np
import pandas as pd
from dataclasses_json import dataclass_json
from scipy.interpolate import interp1d

from hisim import component as cp, loadtypes as lt, utils
from hisim.component import ComponentInput, ComponentOutput, SingleTimeStepValues
from hisim.config import ComponentID, ConfigBase, DisplayConfig, constructor, preset
from hisim.contracts.cost_facts import CostRelevance
from hisim.contracts.energy_ports import EnergyPort
from hisim.contracts.energy_ratio import EnergyRatio, EnergyRatioName
from hisim.contracts.kpi_structure import KpiEntry, KpiTagEnumClass
from hisim.physics_constants import PhysicsConfig
from hisim.simulationparameters import SimulationParameters

ELECTROLYZER_TABLE_FILE_NAME = "electrolyzer_manufacturer_config.json"
ELECTROLYZER_VARIANTS_SECTION = "Electrolyzer variants"


def electrolyzer_table_path() -> Path:
    """Returns the path of the manufacturer table every electrolyzer reader looks a device up in."""
    return Path(utils.HISIMPATH["inputs"]) / ELECTROLYZER_TABLE_FILE_NAME


def read_electrolyzer_variant(
    electrolyzer_name: str,
    required_fields: Sequence[str] = (),
) -> Dict[str, Any]:
    """Returns one device's row of the manufacturer table, or refuses naming the rows that exist.

    The three configurations built from that table -- the electrolyzer's own, its L1 controller's
    and the L2 PtX controller's -- share this one lookup so that a device name is accepted or
    refused identically wherever it is written. Two of them used to answer a name the table does
    not carry with an empty dictionary, which the per-field ``.get(key, 0.0)`` fallbacks behind it
    turned into a machine rated at zero kW: a mistyped name produced a plausible-looking run with
    an idle electrolyzer instead of an error. Both the unknown name and a row missing a field a
    caller asked for are refused here, with the message naming what is missing and what exists,
    the way the energy-system error catalogue words its rejections.

    A missing table file is not caught: the ``FileNotFoundError`` carries the path it looked for,
    which is what a caller needs, and no substitute for the file exists. Only the presence of a
    required field is checked, not its value: five of the nine rows write ``standby_load`` as
    ``null``, and each configuration says itself whether it can do without that value: those of the
    two controllers refuse it, the electrolyzer's does not read it.

    Args:
        electrolyzer_name: the device name as written by the setup or the configuration file.
        required_fields: the field names the caller is about to read out of the row. Each one is
            checked here so that a row missing a field is refused by name rather than silently
            read as a zero.

    Returns:
        The row of "Electrolyzer variants" belonging to that device.

    Raises:
        ValueError: if no device of that name is in the table, or if the device's row does not
            carry one of ``required_fields``.
    """
    config_file = electrolyzer_table_path()
    with config_file.open("r", encoding="utf-8") as json_file:
        data = json.load(json_file)
    electrolyzer_variants: Dict[str, Dict[str, Any]] = data[ELECTROLYZER_VARIANTS_SECTION]

    if electrolyzer_name not in electrolyzer_variants:
        available = sorted(electrolyzer_variants)
        hint = difflib.get_close_matches(electrolyzer_name, available, n=3)
        did_you_mean = f"Did you mean: {', '.join(hint)}? " if hint else ""
        raise ValueError(
            f"Electrolyzer {electrolyzer_name!r} is not in {config_file}. "
            f"{did_you_mean}"
            f"Available: {', '.join(available)}."
        )

    variant: Dict[str, Any] = electrolyzer_variants[electrolyzer_name]
    missing = [field_name for field_name in required_fields if field_name not in variant]
    if missing:
        raise ValueError(
            f"The entry for electrolyzer {electrolyzer_name!r} in {config_file} carries no "
            f"{', '.join(missing)}. Present: {', '.join(sorted(variant))}."
        )
    return variant


def check_electrolyzer_load_band(
    *,
    name: str,
    standby_load_in_kilowatt: float | None,
    min_load_in_kilowatt: float,
    nom_load_in_kilowatt: float,
    max_load_in_kilowatt: float,
) -> None:
    """Refuse loads no electrolyzer can have.

    For example, 10, 20, 100 and 110 kW are a load band; 10, 20, 100 and 90 kW are none. The L1 controller of the
    electrolyzer and the L2 PtX controller are built from the same row of the manufacturer table, so both check it here.

    Args:
        name: The name of the controller, for the message.
        standby_load_in_kilowatt: The load the machine draws while it stands by; ``None`` where the table does not know it.
        min_load_in_kilowatt: The lowest load it runs at.
        nom_load_in_kilowatt: Its nominal load.
        max_load_in_kilowatt: The highest load it takes.

    Raises:
        ValueError: Unless ``0 < standby_load <= min_load <= nom_load <= max_load``, all of them stated and finite.
    """
    if standby_load_in_kilowatt is None:
        raise ValueError(f"{name}: the standby_load of the electrolyzer is not known; state it in kW.")
    if not 0.0 < standby_load_in_kilowatt <= min_load_in_kilowatt <= nom_load_in_kilowatt <= max_load_in_kilowatt < math.inf:
        raise ValueError(
            f"{name}: the loads must be 0 < standby_load <= min_load <= nom_load <= max_load, got standby_load {standby_load_in_kilowatt}, "
            f"min_load {min_load_in_kilowatt}, nom_load {nom_load_in_kilowatt} and max_load {max_load_in_kilowatt} kW."
        )


@dataclass_json
@dataclass
class ElectrolyzerConfig(ConfigBase):
    """Configuration of one water electrolyzer: its technology, its load band and its cell.

    The machine is either one of the nine devices of the bundled manufacturer table, named
    through :meth:`for_device`, or the alkaline machine :meth:`preset_alkaline` builds::

        ElectrolyzerConfig.for_device("Electrolyzer", electrolyzer_name="HTecME450")
        ElectrolyzerConfig.preset_alkaline("Electrolyzer")
    """

    MAIN_CLASS = "hisim.components.generic_electrolyzer_h2.Electrolyzer"

    component_id: ComponentID
    #: Technology of the cell stack as the manufacturer table spells it, e.g. ``"Alkaline"``,
    #: ``"PEM"`` or ``"SolidOxide"``. It selects the curve the hydrogen production is read from.
    electrolyzer_type: str = "Alkaline"
    #: Nominal electrical load of the machine in kW, the rating its investment cost scales by.
    nom_load: float = 100.0  # [kW]
    #: Highest electrical load the machine accepts in kW; never below ``nom_load``.
    max_load: float = 110.0  # [kW]
    #: Hydrogen mass flow at the nominal load, in kg/h.
    nom_h2_flow_rate: float = 100.0  # [kg/h]
    #: Faraday efficiency of the cell, the share of the current that actually splits water.
    faraday_eff: float = 1.0
    #: Nominal current density of the cell in A/cm2.
    i_cell_nom: float = 0.3
    #: How fast the load may rise, in percent of the nominal load per second.
    ramp_up_rate: float = 0.1  # [%/s]
    #: How fast the load may fall, in percent of the nominal load per second.
    ramp_down_rate: float = 0.2  # [%/s]

    def __post_init__(self) -> None:
        """Refuses a non-positive nominal load, or a maximum load below it.

        The capex scales by ``nom_load``, so a machine rated at zero or less would be costed at
        zero euros and reported as an answer -- a device that reads as free rather than as
        unrated; and a maximum load below the nominal one describes a machine that cannot reach
        its own rating, which the load distribution would follow into wrong numbers instead of
        stopping. The configuration is where both stop.

        Raises:
            ValueError: For a ``nom_load`` that is not strictly positive, or a ``max_load``
                below ``nom_load``.
        """
        if self.nom_load <= 0.0:
            raise ValueError(
                f"The electrolyzer nominal load must be strictly positive, not {self.nom_load} kW. "
                "It is what the investment cost is scaled by, so an unrated machine would be costed as free."
            )
        if self.max_load < self.nom_load:
            raise ValueError(
                "The electrolyzer maximum load must not be below its nominal load: "
                f"{self.max_load} kW < {self.nom_load} kW describes a machine that cannot reach its own rating."
            )

    @preset(note="alkaline stack, 100 kW nominal")
    @classmethod
    def preset_alkaline(cls, name: str) -> "ElectrolyzerConfig":
        """The 100 kW alkaline machine, the one electrolyzer this library states rather than reads.

        The field defaults are that machine: an alkaline stack rated at 100 kW and accepting up
        to 110 kW, 100 kg of hydrogen an hour at the nominal point, a Faraday efficiency of 1.0,
        0.3 A/cm2 of nominal current density and ramps of 0.1 and 0.2 %/s. It is named after the
        technology rather than ``standard`` because the technology is what distinguishes it from
        the table's PEM and solid-oxide devices, which :meth:`for_device` reaches.

        Args:
            name: The instance name, which becomes the configuration's component identity.

        Returns:
            ElectrolyzerConfig: The preset configuration.
        """
        return cls(component_id=ComponentID(name=name))

    #: the manufacturer-table fields this configuration reads without a fallback, checked first.
    TABLE_FIELDS: ClassVar[Tuple[str, ...]] = ("electrolyzer_type", "nom_load", "max_load")

    @staticmethod
    def read_config(electrolyzer_name: str) -> Dict[str, Any]:
        """Returns the manufacturer table's row for that device; see :func:`read_electrolyzer_variant`.

        Args:
            electrolyzer_name: the device name as written by the setup or the configuration file.

        Returns:
            The row of "Electrolyzer variants" belonging to that device, carrying every field in
            :attr:`TABLE_FIELDS`.

        Raises:
            ValueError: if no device of that name is in the table, or its row lacks the type or
                one of the two ratings, which are read without a fallback.
        """
        return read_electrolyzer_variant(electrolyzer_name, required_fields=ElectrolyzerConfig.TABLE_FIELDS)

    @constructor(note="one device of the bundled electrolyzer manufacturer table")
    @classmethod
    def for_device(cls, name: str, electrolyzer_name: str) -> "ElectrolyzerConfig":
        """Builds the machine one row of the manufacturer table describes.

        The table ships nine devices and a preset name is wire format forever, so the eight the
        preset does not pin are reached by naming them::

            ElectrolyzerConfig.for_device("Electrolyzer", electrolyzer_name="HTecME450")

        An unknown name is refused here, by :meth:`read_config`, with the names the table does
        carry -- the configuration is where a mistyped device stops, rather than a machine rated
        at zero kW reaching the simulation.

        Args:
            name: Instance name of the electrolyzer; its ``ComponentID`` is built from it.
            electrolyzer_name: The device name as the manufacturer table spells it, e.g.
                ``"HTecME450"``.

        Returns:
            A fresh configuration of that device; nothing about it is shared with any other
            instance.

        Raises:
            ValueError: If no device of that name is in the table, or its row lacks the type or
                one of the two ratings.
        """
        # The type and the two ratings are read without a fallback: a variant that carries
        # neither is a broken input file, and defaulting them would silently produce a machine
        # that __post_init__ refuses -- or, worse, one costed as free -- instead of naming the
        # key. read_config has already checked all three are there, naming the device if not.
        # The five remaining figures read as zero from a row that omits them, which is what the
        # table's readers have always done; every shipped row carries all five.
        row = cls.read_config(electrolyzer_name)
        return cls(
            component_id=ComponentID(name=name),
            electrolyzer_type=row["electrolyzer_type"],
            nom_load=row["nom_load"],
            max_load=row["max_load"],
            nom_h2_flow_rate=row.get("nom_h2_flow_rate", 0.0),
            faraday_eff=row.get("faraday_eff", 0.0),
            i_cell_nom=row.get("i_cell_nom", 0.0),
            ramp_up_rate=row.get("ramp_up_rate", 0.0),
            ramp_down_rate=row.get("ramp_down_rate", 0.0),
        )


class Electrolyzer(cp.PhysicsComponent):
    """The Electrolszer class receives load and state inputs and calculates different outputs.

    Parameters
    ----------
    name : str
        Name of the electrolyzer variant.

    type : str
        Technology type of the electrolyzer.

    nom_load : float
        Nominal load of the electrolyzer in [kW].

    max_load : float
        Maximum load of the electrolyzer in [kW].

    nom_h2_flow_rate : float
        Hydrogen flow rate at nominal conditions in [kg/h].

    faraday_eff : float
        Measure of the efficiency of the given electrochemical transformation.
        It is defined by given literature.

    i_cell_nom : float
        Nominal current density of the electrolyzer in [A/cm^2].

    ramp_up_rate : float
        Ramp up rate of the electrolyzer in [% of nom_load/s].

    ramp_down_rate : float
        Ramp down rate of the electrolyzer in [% of nom_load/s].

    Its energy ports: the electricity it draws, ``CurrentLoad`` (``CONSUMPTION``), the hydrogen it produces as a mass
    flow in kg/s, ``CurrentHydrogenFlowRate`` (``PRODUCTION`` of hydrogen, which the balance counts by its lower heating
    value), and the difference of the two, ``ConversionLossInWatt`` (``LOSS`` of electricity). The production rates
    are computed in kg/h, as the manufacturer table states the nominal flow; the hydrogen, oxygen and water flows are
    published in kg/s. For example, 18.875 kg/h of hydrogen are published as 5.243e-3 kg/s, which the balance counts
    as 629 kW of hydrogen.
    """

    cost_relevance = CostRelevance.PRICED

    #: The lower heating value of hydrogen, in J/kg: what the conversion loss subtracts per kilogram produced, the
    #: value the balance counts the hydrogen port by.
    HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG: ClassVar[float] = PhysicsConfig.get_properties_for_energy_carrier(
        lt.LoadTypes.GREEN_HYDROGEN
    ).lower_heating_value_in_joule_per_kg
    #: Seconds per hour, to turn the production rates in kg/h into the published kg/s.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    #: Watts per kilowatt: the load is held in kW and published in W.
    WATTS_PER_KILOWATT: ClassVar[float] = 1000.0
    #: The technology whose production follows a curve of the system efficiency instead of a polarization curve.
    SOLID_OXIDE: ClassVar[str] = "SolidOxide"
    #: The files of the inputs folder with the curves of the technologies.
    POLARIZATION_CURVE_FILE_NAME: ClassVar[str] = "electrolyzer_polarization_curve_data.json"
    EFFICIENCY_CURVE_FILE_NAME: ClassVar[str] = "electrolyzer_efficiency_curve_data.json"

    # Inputs
    LoadInput = "LoadInput"
    InputState = "InputState"

    # Outputs
    ElectrolyzerState = "ElectrolyzerState"
    CurrentLoad = "CurrentLoad"  # current load regarding the ramp-up and -down process
    TotalEnergyConsumed = "TotalEnergyConsumed"
    CurrentHydrogenFlowRate = "CurrentHydrogenFlowRate"
    CurrentOxygenFlowRate = "CurrentOxygenFlowRate"
    CurrentWaterFlowRate = "CurrentWaterFlowRate"
    TotalHydrogenProduced = "TotalHydrogenProduced"
    TotalOxygenProduced = "TotalOxygenProduced"
    TotalWaterDemand = "TotalWaterDemand"

    CurrentEfficiency = "CurrentEfficiency"
    OperatingTime = "OperatingTime"
    #: The electricity drawn in the step minus the hydrogen produced, in W.
    ConversionLossInWatt = "ConversionLossInWatt"

    TotalWarmStartTime = "TotalWarmStartTime"
    WarmStartCycles = "WarmStartCycles"
    TotalColdStartTime = "TotalColdStartTime"
    ColdStartCycles = "ColdStartCycles"
    TotalRampUpTime = "TotalRampUpTime"
    TotalRampDownTime = "TotalRampDownTime"

    #: The three outputs the component integrates itself, keyed by output field name and mapped
    #: to the KPI name, the KPI unit string and the unit the column must declare. That expected
    #: unit is matched when a column is selected, because a component may publish the same
    #: quantity in two units and reading the wrong one would be off by a factor rather than
    #: absent. Both the KPI entries and the operating costs read these, through
    #: :meth:`Electrolyzer.read_cumulative_totals`.
    CUMULATIVE_TOTALS: ClassVar[Dict[str, Tuple[str, str, lt.Units]]] = {
        TotalHydrogenProduced: ("Hydrogen produced", "kg", lt.Units.KG),
        TotalEnergyConsumed: ("Electrical energy consumed", "kWh", lt.Units.KWH),
        OperatingTime: ("Operating time", "h", lt.Units.HOURS),
    }

    def __init__(
        self,
        my_simulation_parameters: SimulationParameters,
        config: ElectrolyzerConfig,
        my_display_config: DisplayConfig = DisplayConfig(),
    ):
        """Constructs all the neccessary attributes."""
        self.electrolyzerconfig = config

        self.technology_type = config.electrolyzer_type
        if self.technology_type is None:
            raise ValueError("Electrolyzer type should not be None. Please choose a different electrolyzer for config.")
        self.nom_load = config.nom_load
        self.max_load = config.max_load
        self.nom_h2_flow_rate = config.nom_h2_flow_rate
        self.faraday_eff = config.faraday_eff
        self.i_cell_nom = config.i_cell_nom
        self.ramp_up_rate = config.ramp_up_rate
        self.ramp_down_rate = config.ramp_down_rate

        self.my_simulation_parameters = my_simulation_parameters
        self.config = config
        component_name = self.get_component_name()
        super().__init__(
            name=component_name,
            my_simulation_parameters=my_simulation_parameters,
            my_config=config,
            my_display_config=my_display_config,
        )

        # =================================================================================================================================
        # Input channels
        self.load_input: ComponentInput = self.add_input(
            self.component_name,
            Electrolyzer.LoadInput,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KILOWATT,
            False,
        )

        # get the state from the controller
        self.input_state: ComponentInput = self.add_input(
            self.component_name,
            Electrolyzer.InputState,
            lt.LoadTypes.ACTIVATION,
            lt.Units.ANY,
            True,
        )
        # =================================================================================================================================
        # Output channels

        self.current_load: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.CurrentLoad,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            postprocessing_flag=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
            output_description=(
                "The electricity the electrolyzer draws in the step, in W, >= 0: the load it follows, within its ramp "
                "rates."
            ),
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ELECTRICITY),
        )
        self.conversion_loss_channel: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.ConversionLossInWatt,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description=(
                "The electricity the electrolyzer loses in the step, in W: the electricity it draws minus the hydrogen "
                "it produces by its lower heating value; all of the electricity while it stands by."
            ),
            energy_port=EnergyPort(lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ELECTRICITY),
        )

        self.total_energy_consumed: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.TotalEnergyConsumed,
            lt.LoadTypes.ELECTRICITY,
            lt.Units.KWH,
            output_description="Total load used for hydrogen production",
            aggregation=lt.OutputAggregation.LAST,
        )

        # Set total ramp-up time output
        self.total_ramp_up_time: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.TotalRampUpTime,
            lt.LoadTypes.TIME,
            lt.Units.SECONDS,
            output_description="Total ramp-up time",
            aggregation=lt.OutputAggregation.LAST,
        )

        # Set total ramp-down time output
        self.total_ramp_down_time: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.TotalRampDownTime,
            lt.LoadTypes.TIME,
            lt.Units.SECONDS,
            output_description="Total ramp-down time",
            aggregation=lt.OutputAggregation.LAST,
        )

        # Set state output
        self.electrolyzer_state: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.ElectrolyzerState,
            lt.LoadTypes.ACTIVATION,
            lt.Units.ANY,
            output_description="Current state of electrolyzer",
            aggregation=lt.OutputAggregation.NONE,
        )

        # current hydrogen output
        self.hydrogen_flow_rate: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.CurrentHydrogenFlowRate,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG_PER_SEC,
            output_description="The hydrogen the electrolyzer produces in the step, in kg/s, >= 0.",
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.HYDROGEN),
        )
        # Total hydrogen produced
        self.total_hydrogen: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.TotalHydrogenProduced,
            lt.LoadTypes.GREEN_HYDROGEN,
            lt.Units.KG,
            output_description="Total hydrogen produced during simulation time",
            aggregation=lt.OutputAggregation.LAST,
        )
        # current oxygen output
        self.oxygen_flow_rate: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.CurrentOxygenFlowRate,
            lt.LoadTypes.OXYGEN,
            lt.Units.KG_PER_SEC,
            output_description="The oxygen the electrolyzer produces in the step, in kg/s, >= 0.",
        )
        # Total oxygen produced
        self.total_oxygen: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.TotalOxygenProduced,
            lt.LoadTypes.OXYGEN,
            lt.Units.KG,
            output_description="Total oxygen produced during simulation time",
            aggregation=lt.OutputAggregation.LAST,
        )
        # current water demand
        self.water_flow_rate: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.CurrentWaterFlowRate,
            lt.LoadTypes.WATER,
            lt.Units.KG_PER_SEC,
            output_description="The water the electrolyzer takes in the step, in kg/s, >= 0.",
        )
        # Total water demand
        self.total_water: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.TotalWaterDemand,
            lt.LoadTypes.WATER,
            lt.Units.KG,
            output_description="Total water demand during simulation time",
            aggregation=lt.OutputAggregation.LAST,
        )
        # Current efficiency
        self.current_efficiency_state: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.CurrentEfficiency,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            output_description="Current efficiency based on the efficiency curve",
            aggregation=lt.OutputAggregation.RATIO,
        )

        # Total operating time
        self.operating_time: ComponentOutput = self.add_output(
            self.component_name,
            Electrolyzer.OperatingTime,
            lt.LoadTypes.TIME,
            lt.Units.HOURS,
            output_description="Total time the electorlyzer is operating (on)",
            aggregation=lt.OutputAggregation.LAST,
        )
        # =================================================================================================================================
        # Transfer and storage of states

        self.current_load_state = 0.0
        self.total_ramp_up_count_state = 0.0
        self.total_ramp_down_count_state = 0.0
        self.total_warm_start_count = 0.0
        self.total_cold_start_count = 0.0
        self.total_warm_start_cycles = 0
        self.total_cold_start_cycles = 0
        self.current_warm_start_count = 0.0
        self.current_cold_start_count = 0.0
        self.total_hydrogen_produced = 0.0
        self.total_oxygen_produced = 0.0
        self.total_water_demand = 0.0
        self.total_operating_time = 0.0
        self.total_energy = 0.0

        self.current_load_previous_state = self.current_load_state
        self.total_ramp_up_count_previous_state = self.total_ramp_up_count_state
        self.total_ramp_down_count_previous_state = self.total_ramp_down_count_state
        self.total_warm_start_count_previous_state = self.total_warm_start_count
        self.total_cold_start_count_previous_state = self.total_cold_start_count
        self.total_warm_start_cycles_previous = self.total_warm_start_cycles
        self.total_cold_start_cycles_previous = self.total_cold_start_cycles
        self.current_warm_start_count_previous = self.current_warm_start_count
        self.current_cold_start_count_previous = self.current_cold_start_count
        self.total_hydrogen_produced_previous = self.total_hydrogen_produced
        self.total_oxygen_produced_previous = self.total_oxygen_produced
        self.total_water_demand_previous = self.total_water_demand
        self.total_operating_time_previous = self.total_operating_time
        self.total_energy_previous = self.total_energy

        #: The hydrogen flow in kg/h over the load in kW, of every technology but solid oxide; set by i_prepare_simulation.
        self.hydrogen_production_curve: Callable[[float], Any]
        #: The hydrogen per electricity in kg/kWh over the load in kW, likewise.
        self.specific_hydrogen_production_curve: Callable[[float], Any]
        #: The points of the efficiency curve of a solid-oxide machine; set by i_prepare_simulation.
        self.efficiency_curve_data: Dict[str, List[float]]

    @staticmethod
    def read_curve_data(file_name: str, electrolyzer_type: str) -> Dict[str, List[float]]:
        """Return the curve data of one electrolyzer technology from a JSON file of the inputs folder.

        Args:
            file_name: The name of the file, for example :attr:`POLARIZATION_CURVE_FILE_NAME`.
            electrolyzer_type: The technology as the file spells it, for example ``"PEM"``.

        Returns:
            The data points by quantity, for example ``i_cell`` in A/cm² and ``U_cell`` in V.

        Raises:
            ValueError: If the file has no curve of that technology.
        """
        with (Path(utils.HISIMPATH["inputs"]) / file_name).open("r", encoding="utf-8") as file:
            data: Dict[str, Dict[str, List[float]]] = json.load(file)
        if electrolyzer_type not in data:
            raise ValueError(
                f"{electrolyzer_type} is invalid technology. Supported technologies are: {', '.join(data.keys())}"
            )
        return data[electrolyzer_type]

    @staticmethod
    def hydrogen_production_curves(
        *,
        electrolyzer_type: str,
        nominal_load_in_kilowatt: float,
        nominal_hydrogen_flow_in_kilogram_per_hour: float,
        faraday_efficiency: float,
        nominal_current_density_in_ampere_per_cm2: float,
    ) -> Tuple[Callable[[float], Any], Callable[[float], Any]]:
        """Return the hydrogen production over the electrical load, from the polarization curve of the technology.

        The polarization curve gives the voltage of a cell at each current density. The hydrogen flow is proportional to
        the current, the power of the stack to current times voltage. The auxiliary power is what the nominal load
        exceeds the demand of the stack at the nominal hydrogen flow by; it is taken as constant. The stack is scaled to
        the whole nominal load, so the curve reaches the nominal flow at the nominal load plus the auxiliary power.

        Args:
            electrolyzer_type: The technology, ``"Alkaline"`` or ``"PEM"``.
            nominal_load_in_kilowatt: The nominal electrical load.
            nominal_hydrogen_flow_in_kilogram_per_hour: The hydrogen flow at the nominal current density.
            faraday_efficiency: The share of the current that splits water, 0 to 1.
            nominal_current_density_in_ampere_per_cm2: The current density at which the cell makes the nominal flow.

        Returns:
            Two functions of the electrical load in kW: the hydrogen flow in kg/h, and the hydrogen per electricity in
            kg/kWh.

        Raises:
            ValueError: If there is no polarization curve of the technology.
        """
        curve_data = Electrolyzer.read_curve_data(Electrolyzer.POLARIZATION_CURVE_FILE_NAME, electrolyzer_type)
        i_cell_in_ampere_per_cm2 = np.array(curve_data["i_cell"])
        u_cell_in_volt = np.array(curve_data["U_cell"])

        f_constant_in_coulomb_per_mol = 96485
        m_h2_in_gram_per_mol = 2.01588

        # from the nominal current density to the auxiliary power
        stack_demand_in_kilowatt_hour_per_kilogram = (
            u_cell_in_volt * (2 * f_constant_in_coulomb_per_mol) / (m_h2_in_gram_per_mol / 1000) / 1000 / 3600
        ) / faraday_efficiency
        nominal_stack_demand_in_kilowatt_hour_per_kilogram = np.interp(
            nominal_current_density_in_ampere_per_cm2, i_cell_in_ampere_per_cm2, stack_demand_in_kilowatt_hour_per_kilogram
        )
        auxiliary_power_in_kilowatt = nominal_load_in_kilowatt - (
            nominal_stack_demand_in_kilowatt_hour_per_kilogram * nominal_hydrogen_flow_in_kilogram_per_hour
        )

        u_cell_nom_in_volt = np.interp(nominal_current_density_in_ampere_per_cm2, i_cell_in_ampere_per_cm2, u_cell_in_volt)
        nominal_power_density_in_watt_per_cm2 = nominal_current_density_in_ampere_per_cm2 * u_cell_nom_in_volt

        hydrogen_flow_in_kilogram_per_hour = (
            i_cell_in_ampere_per_cm2 / nominal_current_density_in_ampere_per_cm2 * nominal_hydrogen_flow_in_kilogram_per_hour
        )
        p_cell_in_watt_per_cm2 = i_cell_in_ampere_per_cm2 * u_cell_in_volt
        stack_power_in_kilowatt = p_cell_in_watt_per_cm2 / nominal_power_density_in_watt_per_cm2 * nominal_load_in_kilowatt
        system_power_in_kilowatt = stack_power_in_kilowatt + auxiliary_power_in_kilowatt
        # proportional to the efficiency of the system
        hydrogen_in_kilogram_per_kilowatt_hour = hydrogen_flow_in_kilogram_per_hour / system_power_in_kilowatt
        return (
            interp1d(system_power_in_kilowatt, hydrogen_flow_in_kilogram_per_hour, kind="quadratic"),
            interp1d(system_power_in_kilowatt, hydrogen_in_kilogram_per_kilowatt_hour, kind="quadratic"),
        )

    @staticmethod
    def soec_efficiency(
        efficiency_curve_data: Dict[str, List[float]], current_load_in_kilowatt: float, max_load_in_kilowatt: float, state: float
    ) -> Tuple[float, float]:
        """Calculate SOEC (Solid Oxide Electrolyzer Cell) efficiency and hydrogen production rate.

        Args:
            efficiency_curve_data: The system efficiency (``sys_eff``) over the share of the maximum load (``load_perc``).
            current_load_in_kilowatt: The current electrical load.
            max_load_in_kilowatt: The highest electrical load.
            state: Operating state (1 = on, 0 = standby, -1 = off)

        Returns:
            A 2-tuple containing:
                - current_sys_eff_soec: Current system efficiency (dimensionless, 0-1)
                - current_h2_production_rate: Hydrogen production rate [kg/h]
        """
        if state == 1:
            current_load_percentage = current_load_in_kilowatt / max_load_in_kilowatt
            # Interpolation
            current_sys_eff_soec = float(
                np.interp(current_load_percentage, efficiency_curve_data["load_perc"], efficiency_curve_data["sys_eff"])
            )

        else:
            current_sys_eff_soec = 0.0

        lhv_h2 = 33.33  # [kWh/kg]

        current_h2_production_rate = (current_sys_eff_soec * current_load_in_kilowatt) / lhv_h2  # [kg/h]

        return current_sys_eff_soec, current_h2_production_rate

    def h2_production_rate(self, current_load_in_kilowatt: float, state: float) -> Tuple[float, float]:
        """Return the hydrogen production and the efficiency at a load, from the curves built with the component.

        Args:
            current_load_in_kilowatt: The current electrical load.
            state: Operating state (1 = on, 0 = standby, -1 = off); without a run there is no production.

        Returns:
            A 2-tuple containing:
                - current_h2_production_rate: Current hydrogen production rate [kg/h]
                - current_eff: Current efficiency (dimensionless, based on LHV of H2 = 33.33 kWh/kg)
        """
        if state != 1:
            return 0.0, 0.0
        current_h2_production_rate = float(self.hydrogen_production_curve(current_load_in_kilowatt))
        current_spec_h2_production_rate = float(self.specific_hydrogen_production_curve(current_load_in_kilowatt))
        return current_h2_production_rate, current_spec_h2_production_rate * 33.33  # LHV H2 33.33 kWh/kg

    def oxygen_production(self, current_h2_production_rate):
        """Calculate oxygen production rate based on hydrogen production.

        Returns the produced flow rate of oxygen,
        based on the current hydrogen flow rate using stoichiometric ratios.

        Args:
            current_h2_production_rate (float): Current hydrogen production rate [kg/h]

        Returns:
            float: Oxygen production rate [kg/h]
        """
        m_o2 = 31.9988
        m_h2 = 2.01588
        m_dot_o2 = (m_o2 / m_h2) * 0.5 * current_h2_production_rate  # Kurzweil (2018) - Elektrolyse von Wasser
        return m_dot_o2

    def water_demand(self, current_h2_production_rate):
        """Calculate water demand based on hydrogen production rate.

        Returns the water demand flow rate,
        based on the current hydrogen flow rate using stoichiometric ratios.

        Args:
            current_h2_production_rate (float): Current hydrogen production rate [kg/h]

        Returns:
            float: Water demand flow rate [kg/h]
        """
        m_h2o = 18.01528
        m_h2 = 2.01588
        m_dot_h2o = (m_h2o / m_h2) * current_h2_production_rate  # Kurzweil (2018) - Elektrolyse von Wasser
        return m_dot_h2o

    def i_save_state(self) -> None:
        """Saves the current state."""
        self.current_load_previous_state = self.current_load_state
        self.total_ramp_up_count_previous_state = self.total_ramp_up_count_state
        self.total_ramp_down_count_previous_state = self.total_ramp_down_count_state
        self.total_warm_start_count_previous_state = self.total_warm_start_count
        self.total_cold_start_count_previous_state = self.total_cold_start_count
        self.total_warm_start_cycles_previous = self.total_warm_start_cycles
        self.total_cold_start_cycles_previous = self.total_cold_start_cycles
        self.current_warm_start_count_previous = self.current_warm_start_count
        self.current_cold_start_count_previous = self.current_cold_start_count
        self.total_hydrogen_produced_previous = self.total_hydrogen_produced
        self.total_oxygen_produced_previous = self.total_oxygen_produced
        self.total_water_demand_previous = self.total_water_demand
        self.total_operating_time_previous = self.total_operating_time
        self.total_energy_previous = self.total_energy

    def i_doublecheck(self, timestep: int, stsv: SingleTimeStepValues) -> None:
        """Doublechecks."""
        pass

    def i_restore_state(self) -> None:
        """Restores previous state."""
        self.current_load_state = self.current_load_previous_state
        self.total_ramp_up_count_state = self.total_ramp_up_count_previous_state
        self.total_ramp_down_count_state = self.total_ramp_down_count_previous_state
        self.total_warm_start_count = self.total_warm_start_count_previous_state
        self.total_cold_start_count = self.total_cold_start_count_previous_state
        self.total_warm_start_cycles = self.total_warm_start_cycles_previous
        self.total_cold_start_cycles = self.total_cold_start_cycles_previous
        self.current_warm_start_count = self.current_warm_start_count_previous
        self.current_cold_start_count = self.current_cold_start_count_previous
        self.total_hydrogen_produced = self.total_hydrogen_produced_previous
        self.total_oxygen_produced = self.total_oxygen_produced_previous
        self.total_water_demand = self.total_water_demand_previous
        self.total_operating_time = self.total_operating_time_previous
        self.total_energy = self.total_energy_previous

    def i_prepare_simulation(self) -> None:
        """Read the curve data and build the curves once, since every pass of every step evaluates them."""
        if self.technology_type == self.SOLID_OXIDE:
            self.efficiency_curve_data = self.read_curve_data(self.EFFICIENCY_CURVE_FILE_NAME, self.technology_type)
        else:
            self.hydrogen_production_curve, self.specific_hydrogen_production_curve = self.hydrogen_production_curves(
                electrolyzer_type=self.technology_type,
                nominal_load_in_kilowatt=self.nom_load,
                nominal_hydrogen_flow_in_kilogram_per_hour=self.nom_h2_flow_rate,
                faraday_efficiency=self.faraday_eff,
                nominal_current_density_in_ampere_per_cm2=self.i_cell_nom,
            )

    def i_simulate(self, timestep: int, stsv: SingleTimeStepValues, force_convergence: bool) -> None:
        """Calculate the step from the inputs and the state at its start, in forced passes too."""
        # get provided electricity
        p_el = stsv.get_input_value(self.load_input)

        # get state input
        state = stsv.get_input_value(self.input_state)

        # Variables
        nominal_load = self.nom_load
        ramp_up_rate = self.ramp_up_rate
        ramp_down_rate = self.ramp_down_rate
        seconds_per_timestep = self.my_simulation_parameters.seconds_per_timestep  # [s/timestep]

        # ramp up per timestep calculation
        ramp_up_per_timestep = nominal_load * ramp_up_rate * seconds_per_timestep
        total_ramp_up_per_timestep = ramp_up_per_timestep

        # ramp down per timestep calculation
        ramp_down_per_timestep = nominal_load * ramp_down_rate * seconds_per_timestep
        total_ramp_down_per_timestep = ramp_down_per_timestep

        # calculating load input
        new_load = abs(p_el - self.current_load_state)
        # pdb.set_trace()
        if state == 1:
            self.total_operating_time += seconds_per_timestep / 3600
            # pdb.set_trace()
            """the ramping process"""
            if new_load == nominal_load:
                self.current_load_state = nominal_load
                self.total_ramp_up_count_state += 0
                self.total_ramp_down_count_state += 0
                # pdb.set_trace()
            if new_load == 0:
                self.current_load_state = self.current_load_state
                self.total_ramp_up_count_state += 0
                self.total_ramp_down_count_state += 0
                # pdb.set_trace()
            # Ramping up
            if new_load >= total_ramp_up_per_timestep and self.current_load_state < p_el:
                self.total_ramp_up_count_state += seconds_per_timestep
                self.current_load_state += total_ramp_up_per_timestep
                # pdb.set_trace()
            elif self.current_load_state < p_el and new_load < total_ramp_up_per_timestep:
                percentage_ramp_up_per_timestep = new_load / total_ramp_up_per_timestep
                self.total_ramp_up_count_state += percentage_ramp_up_per_timestep * seconds_per_timestep
                # pdb.set_trace()
                if self.current_load_state == 0:
                    self.current_load_state += p_el
                    # pdb.set_trace()
                else:
                    self.current_load_state += new_load
                    # pdb.set_trace()
            # Ramping down
            elif total_ramp_down_per_timestep <= new_load and p_el < self.current_load_state:
                self.total_ramp_down_count_state += seconds_per_timestep
                self.current_load_state -= new_load
                # pdb.set_trace()
            elif p_el < self.current_load_state and new_load < total_ramp_down_per_timestep:
                percentage_ramp_down_per_timestep = new_load / total_ramp_down_per_timestep
                self.total_ramp_down_count_state += percentage_ramp_down_per_timestep * seconds_per_timestep
                self.current_load_state -= new_load
                # pdb.set_trace()
        elif state == 0:
            self.total_ramp_up_count_state += 0
            self.total_ramp_down_count_state += 0
            self.current_load_state = p_el
            # pdb.set_trace()
        elif state == -1:
            self.total_ramp_up_count_state += 0
            self.total_ramp_down_count_state += 0
            self.current_load_state = p_el
            # pdb.set_trace()

        if self.technology_type == self.SOLID_OXIDE:
            current_eff, current_h2_production_rate = self.soec_efficiency(
                self.efficiency_curve_data, self.current_load_state, self.max_load, state
            )
        else:
            current_h2_production_rate, current_eff = self.h2_production_rate(self.current_load_state, state)
        # Current oxygen and water flow rate
        current_flow_rate_oxygen = self.oxygen_production(current_h2_production_rate)
        current_flow_rate_water = self.water_demand(current_h2_production_rate)

        # Calculating total amount of hydrogen, oxygen and water
        total_hydrogen_produced_in_timestep = current_h2_production_rate * (seconds_per_timestep / 3600)
        self.total_hydrogen_produced += total_hydrogen_produced_in_timestep
        total_oxygen_produced_in_timestep = current_flow_rate_oxygen * (seconds_per_timestep / 3600)
        self.total_oxygen_produced += total_oxygen_produced_in_timestep
        total_water_demand_in_timestep = current_flow_rate_water * (seconds_per_timestep / 3600)
        self.total_water_demand += total_water_demand_in_timestep

        self.total_energy += self.current_load_state * (seconds_per_timestep / 3600)

        # Initializing outputs: the rates are computed in kg/h and published in kg/s
        hydrogen_flow_in_kilogram_per_second = current_h2_production_rate / self.SECONDS_PER_HOUR
        stsv.set_output_value(self.hydrogen_flow_rate, hydrogen_flow_in_kilogram_per_second)
        stsv.set_output_value(self.oxygen_flow_rate, current_flow_rate_oxygen / self.SECONDS_PER_HOUR)
        stsv.set_output_value(self.water_flow_rate, current_flow_rate_water / self.SECONDS_PER_HOUR)
        stsv.set_output_value(self.electrolyzer_state, state)
        current_load_in_watt = self.current_load_state * self.WATTS_PER_KILOWATT
        stsv.set_output_value(self.current_load, current_load_in_watt)
        hydrogen_production_in_watt = hydrogen_flow_in_kilogram_per_second * self.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG
        stsv.set_output_value(self.conversion_loss_channel, current_load_in_watt - hydrogen_production_in_watt)
        stsv.set_output_value(self.total_energy_consumed, self.total_energy)

        stsv.set_output_value(self.total_ramp_up_time, self.total_ramp_up_count_state)
        stsv.set_output_value(self.total_ramp_down_time, self.total_ramp_down_count_state)
        stsv.set_output_value(self.total_hydrogen, self.total_hydrogen_produced)
        stsv.set_output_value(self.total_oxygen, self.total_oxygen_produced)
        stsv.set_output_value(self.total_water, self.total_water_demand)
        stsv.set_output_value(self.operating_time, self.total_operating_time)
        stsv.set_output_value(self.current_efficiency_state, current_eff)

    def energy_ratios(self, column: Callable[[str], pd.Series]) -> Dict[EnergyRatioName, EnergyRatio]:
        """Return the hydrogen produced, by its lower heating value, and all electricity drawn, that of standby included."""
        hydrogen_in_watt = column(self.CurrentHydrogenFlowRate) * self.HYDROGEN_LOWER_HEATING_VALUE_IN_JOULE_PER_KG
        return {EnergyRatioName.CONVERSION: EnergyRatio(hydrogen_in_watt, column(self.CurrentLoad))}

    def read_cumulative_totals(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> Dict[str, float]:
        """Read the final value of each of the electrolyzer's three cumulative outputs.

        The component integrates hydrogen, electricity and operating time per timestep itself, so
        the total over the run is the last value of each column rather than its sum -- summing
        would count every earlier timestep again. Both the KPI entries and the operating costs
        need these totals, which is why they are read once here.

        Args:
            all_outputs: every output column of the run, searched for this component's outputs
                by name.
            postprocessing_results: the per-timestep values of those columns.

        Returns:
            Dict[str, float]: the total per output field name, keyed by the field names in
            :attr:`CUMULATIVE_TOTALS`.

        Raises:
            ValueError: if one of the three columns is missing, empty or carries NaN — a value
                pandas would otherwise drop silently — so a total is either read from complete
                values or refused by name, never reported wrongly in silence.
        """
        found: Dict[str, float] = {}
        for index, output in enumerate(all_outputs):
            if output.component_name != self.component_name or output.field_name not in self.CUMULATIVE_TOTALS:
                continue
            name, _, expected_unit = self.CUMULATIVE_TOTALS[output.field_name]
            if output.unit == expected_unit:
                column = postprocessing_results.iloc[:, index]
                if column.empty or bool(column.isna().any()):
                    raise ValueError(
                        f"The electrolyzer output for the KPI '{name}' of {self.component_name} is "
                        f"{'empty' if column.empty else 'carrying NaN'}; the KPI would be silently "
                        "wrong rather than absent, so it is refused instead."
                    )
                found[output.field_name] = float(column.iat[-1])
        missing = [name for field, (name, _, _) in self.CUMULATIVE_TOTALS.items() if field not in found]
        if missing:
            raise ValueError(
                f"The electrolyzer outputs for the KPI(s) {missing} were not found for "
                f"{self.component_name}; they cannot be reported as absent silently."
            )
        return found

    def get_component_kpi_entries(
        self,
        all_outputs: List,
        postprocessing_results: pd.DataFrame,
    ) -> List[KpiEntry]:
        """Calculates KPIs for the electrolyzer and returns all KPI entries as a list.

        Three indicators describe what the unit did over the simulated period, all three read by
        :meth:`read_cumulative_totals`: the hydrogen it produced, the electrical energy it
        consumed doing so, and how long it actually operated.

        Args:
            all_outputs: every output column of the run, searched for this component's outputs
                by name.
            postprocessing_results: the per-timestep values of those columns.

        Returns:
            List[KpiEntry]: the three entries, tagged as Electrolyzer.

        Raises:
            ValueError: if one of the three columns is missing, empty or carries NaN, via
                :meth:`read_cumulative_totals`.
        """
        found = self.read_cumulative_totals(all_outputs, postprocessing_results)
        return [
            KpiEntry(
                name=name,
                unit=unit,
                value=found[field],
                tag=KpiTagEnumClass.ELECTROLYZER,
                description=self.component_name,
            )
            for field, (name, unit, _) in self.CUMULATIVE_TOTALS.items()
        ]

    def write_to_report(self) -> List[str]:
        """Writes a report."""
        lines = []
        for config_string in self.electrolyzerconfig.get_string_dict():
            lines.append(config_string)
        lines.append("Component Name" + str(self.component_name))
        lines.append("Total operating time during simulation: " + str(self.total_operating_time) + " [h]")
        lines.append("Total hydrogen produced during simulation: " + str(self.total_hydrogen_produced) + " [kg]")
        lines.append("Total oxygen produced during simulation: " + str(self.total_oxygen_produced) + " [kg]")
        lines.append("Total water demand during simulation: " + str(self.total_water_demand) + " [kg]")
        lines.append("Total energy consumed during simulation: " + str(self.total_energy) + " [kg]")
        lines.append("Total ramp-up time during simulation: " + str(self.total_ramp_up_count_state) + " [kg]")
        lines.append("Total ramp-down time during simulation: " + str(self.total_ramp_down_count_state) + " [kg]")
        return lines
