"""The building's channels for the heat of devices: which output lands on which, what the inputs add up to, and who may use them."""

import re
import tokenize
from pathlib import Path
from typing import List, Optional

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.building import Building
from hisim.components.building.device_channels import DeviceHeatChannels, DeviceHeatInputs
from hisim.config import ComponentID
from hisim.config.channels import ChannelDeclarationError
from hisim.contracts.energy_ports import EnergyPort
from hisim.setup_rules.energy_ports import RoomHeatNeedsReceiver
from tests import functions_for_testing as fft
from tests.room_air_device import RoomAirDevice
from tests.test_building_one_day_snapshot import OneDaySnapshot

pytestmark = pytest.mark.base

SPACE_HEATING = EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT)
COOLING = EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.COOLING)


def output_of(
    tags: Optional[List[lt.InandOutputType]],
    port: Optional[EnergyPort],
    load_type: lt.LoadTypes = lt.LoadTypes.HEATING,
    unit: lt.Units = lt.Units.WATT,
) -> cp.ComponentOutput:
    """Return the output ``Device.Flow`` with these marks."""
    return cp.ComponentOutput("Device", "Flow", load_type, unit, postprocessing_flag=tags, component_id=ComponentID("Device"), energy_port=port)


class WiredBuilding:
    """The snapshot's building with devices in its room, and the values of one pass."""

    def __init__(self, *devices: RoomAirDevice) -> None:
        """Build the building and let it find the devices.

        Args:
            devices: The devices, in the order the run adds them.
        """
        self.building = Building(
            config=OneDaySnapshot.config_for(OneDaySnapshot.DEFAULT_VARIANT_NAME), my_simulation_parameters=OneDaySnapshot.simulation_parameters()
        )
        for device in devices:
            RoomAirDevice.wire(self.building, device)
        outputs = [output for device in devices for output in device.outputs]
        fft.add_global_index_of_components([*outputs, self.building])
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*outputs, self.building]))

    def give(self, device: RoomAirDevice, heating_in_watt: float, cooling_in_watt: float) -> None:
        """Write what a device gives to the room air and takes from it in this pass."""
        self.stsv.values[device.heat_given.global_index] = heating_in_watt
        self.stsv.values[device.heat_taken.global_index] = cooling_in_watt


@pytest.mark.parametrize(
    ("output", "key"),
    [
        (output_of([], EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE), DeviceHeatChannels.RELEASED),
        (output_of([lt.InandOutputType.HEATING_OF_ROOM_AIR], SPACE_HEATING), DeviceHeatChannels.HEATING),
        (output_of([lt.InandOutputType.COOLING_OF_ROOM_AIR], COOLING, lt.LoadTypes.COOLING), DeviceHeatChannels.COOLING),
        (output_of([], SPACE_HEATING), None),
        (output_of(None, None), None),
    ],
    ids=["a tank's standing loss", "a unit's heat", "a unit's cooling", "a boiler's heat", "a temperature"],
)
def test_the_mark_of_an_output_names_its_channel(output: cp.ComponentOutput, key: Optional[str]) -> None:
    """Catches a boiler's heat for its water circuit read as heat for the room air, which has the same port.

    The setup rule that asks for a receiver has to see the same outputs as the building: it cannot import the building's channels.
    """
    channel = DeviceHeatChannels.channel_of(output)
    assert (channel.key if channel is not None else None) == key
    assert RoomHeatNeedsReceiver.conditions_room_air(output) is (key in (DeviceHeatChannels.HEATING, DeviceHeatChannels.COOLING))


@pytest.mark.parametrize(
    ("output", "message"),
    [
        (output_of([lt.InandOutputType.HEATING_OF_ROOM_AIR, lt.InandOutputType.COOLING_OF_ROOM_AIR], SPACE_HEATING), "several channels"),
        (output_of([lt.InandOutputType.HEATING_OF_ROOM_AIR], EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE), "several channels"),
        (output_of([lt.InandOutputType.HEATING_OF_ROOM_AIR], None), "energy port None"),
        (output_of([lt.InandOutputType.COOLING_OF_ROOM_AIR], SPACE_HEATING, lt.LoadTypes.COOLING), "does not fit"),
        (output_of([lt.InandOutputType.COOLING_OF_ROOM_AIR], COOLING, lt.LoadTypes.ELECTRICITY), "carries ELECTRICITY in W"),
        (output_of([lt.InandOutputType.HEATING_OF_ROOM_AIR], SPACE_HEATING, unit=lt.Units.KILOWATT), "carries HEATING in kW"),
        (output_of([], EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.ROOM_HEAT, negated=True)), "negated=True"),
    ],
    ids=["both tags", "tag and released heat", "no port", "port of the other direction", "other load type", "kW", "opposite sign"],
)
def test_an_output_whose_marks_do_not_fit_its_channel_is_refused(output: cp.ComponentOutput, message: str) -> None:
    """Catches a flow put on the first of two channels, one whose kW are added up as W, and one that books nothing."""
    with pytest.raises(ChannelDeclarationError, match=message) as refused:
        DeviceHeatChannels.channel_of(output)
    assert "Device.Flow" in str(refused.value)


def test_the_building_reads_each_flow_of_a_device_once_with_its_own_half_of_the_transfer() -> None:
    """Catches a flow read twice because an input with a name reads it already, and a port that states the device's half."""
    device = RoomAirDevice("FanCoil")
    both = DeviceHeatChannels.connections_from(device, read_by_name=())  # type: ignore[arg-type]
    assert [(connection.source_component_field_name, connection.source_tags, connection.energy_port) for connection in both] == [
        (RoomAirDevice.HeatGivenInWatt, [lt.InandOutputType.HEATING_OF_ROOM_AIR], EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT)),
        (RoomAirDevice.HeatTakenInWatt, [lt.InandOutputType.COOLING_OF_ROOM_AIR], EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.COOLING)),
    ]
    others = DeviceHeatChannels.connections_from(device, read_by_name=(RoomAirDevice.HeatGivenInWatt,))  # type: ignore[arg-type]
    assert [connection.source_component_field_name for connection in others] == [RoomAirDevice.HeatTakenInWatt]


def test_any_number_of_devices_finds_its_channels() -> None:
    """Two devices give two inputs on each channel for the room air, a building without one has none."""
    first, second = RoomAirDevice("First"), RoomAirDevice("Second")
    inputs = DeviceHeatChannels.inputs_of(WiredBuilding(first, second).building)
    assert [item.src_object_name for item in inputs.heating_room_air] == ["First", "Second"]
    assert [item.src_object_name for item in inputs.cooling_room_air] == ["First", "Second"]
    assert inputs.released == ()
    assert DeviceHeatChannels.inputs_of(WiredBuilding().building) == DeviceHeatInputs()


def test_the_inputs_add_up_with_cooling_subtracted() -> None:
    """One device takes 1500 W, the other gives 400 W: the room air loses 1100 W."""
    first, second = RoomAirDevice("First"), RoomAirDevice("Second")
    wired = WiredBuilding(first, second)
    wired.give(first, 0.0, 1500.0)
    wired.give(second, 400.0, 0.0)
    inputs = DeviceHeatChannels.inputs_of(wired.building)
    assert DeviceHeatInputs.sum_in_watt(inputs.cooling_room_air, wired.stsv) == 1500.0
    assert inputs.net_heat_to_room_air_in_watt(wired.stsv) == -1100.0
    assert DeviceHeatInputs().net_heat_to_room_air_in_watt(wired.stsv) == 0.0


@pytest.mark.parametrize(("heating_in_watt", "cooling_in_watt", "field"), [(-500.0, 0.0, "HeatGivenInWatt"), (0.0, -500.0, "HeatTakenInWatt")])
def test_a_negative_flow_of_the_room_air_is_refused(heating_in_watt: float, cooling_in_watt: float, field: str) -> None:
    """Catches a device whose cooling of -500 W warms the room, also when a second device's flow hides it in the sum."""
    first, second = RoomAirDevice("First"), RoomAirDevice("Second")
    wired = WiredBuilding(first, second)
    wired.give(first, 2000.0, 2000.0)
    wired.give(second, heating_in_watt, cooling_in_watt)
    with pytest.raises(ValueError, match=rf"Second\.{field} publishes -500\.0 W"):
        DeviceHeatChannels.inputs_of(wired.building).net_heat_to_room_air_in_watt(wired.stsv)


def test_the_error_for_a_negative_flow_names_the_device_and_the_building() -> None:
    """Catches a refusal from which nobody learns which of several devices is wrong."""
    wired = WiredBuilding(RoomAirDevice("FanCoil"))
    (item,) = DeviceHeatChannels.inputs_of(wired.building).cooling_room_air
    message = str(DeviceHeatInputs.negative_flow(item, -1.0))
    assert "FanCoil.HeatTakenInWatt publishes -1.0 W" in message and wired.building.component_name in message


def test_the_building_names_no_kind_of_device_for_the_room_air() -> None:
    """No name in the code of the building's package is that of an air conditioner, so the next such device needs no change there.

    Catches an input, a field or a file that ties the building to one kind of device. Comments and docstrings may mention one.
    """
    package = Path(__file__).resolve().parents[1] / "hisim" / "components" / "building"
    sources = sorted(package.rglob("*.py"))
    assert sources
    named = []
    for path in sources:
        with tokenize.open(path) as source:
            names = {token.string for token in tokenize.generate_tokens(source.readline) if token.type == tokenize.NAME}
        named += [f"{path.name}: {name}" for name in sorted({path.stem} | names) if re.search(r"air_?condition(er|ing)", name, re.IGNORECASE)]
    assert not named
