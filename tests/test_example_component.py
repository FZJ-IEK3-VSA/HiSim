"""Test for the Example Component."""

from pathlib import Path

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim import log
from hisim.components import example_component
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from hisim.config import AUTO, ComponentID, SizableFieldKind, describe_config
from hisim.setup_rules.kinds import SetupKind
from tests import functions_for_testing as fft


@pytest.mark.system_setups
def test_example_component() -> None:
    """Verify ExampleComponent build() and i_simulate() produce expected outputs.

    Constructs an ExampleComponent from the default config, wires a fake
    thermal-energy-delivered input (50 W), calls build() with the default
    electricity/capacity/initial-temperature values, then runs one
    simulation step at timestep 10 min and asserts the resulting
    SingleTimeStepValues match the expected t_m_c, electricity_output, and
    stored_energy outputs.
    """

    mysim: SimulationParameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=60)

    # ``capacity`` is a sizable field, so the preset hands back AUTO and the config has to be
    # resolved against the facts of the surrounding system before a component may be built from
    # it. The helper carries the one fact this law reads: the building's conditioned floor area.
    assert example_component.ExampleComponentConfig.preset_standard("ExampleComponent").capacity is AUTO
    my_example_component_config = fft.sized_example_component_config()
    # The law reproduces the literal the module used to carry, exactly: 45 J/K/m2 x 121.2 m2.
    assert (
        my_example_component_config.capacity
        == example_component.ExampleComponentConfig.SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KELVIN_PER_M2
        * fft.DEFAULT_CONDITIONED_FLOOR_AREA_IN_M2
        == 5454.0
    )
    log.information(f"default example component config {my_example_component_config}\n")
    my_example_component = example_component.ExampleComponent(
        config=my_example_component_config, my_simulation_parameters=mysim
    )

    # Define outputs
    thermal_energy_delivered_output = cp.ComponentOutput(
        object_name="source",
        field_name="ThermalEnergyDelivered",
        load_type=lt.LoadTypes.HEATING,
        unit=lt.Units.WATT,
        component_id=ComponentID("source"),
    )
    my_example_component.thermal_energy_delivered_c.source_output = thermal_energy_delivered_output

    number_of_outputs = fft.get_number_of_outputs([my_example_component, thermal_energy_delivered_output])
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    # Add Global Index and set values for fake Inputs
    fft.add_global_index_of_components([my_example_component, thermal_energy_delivered_output])
    stsv.values[thermal_energy_delivered_output.global_index] = 50  # fake thermal energy delivered input

    # Test build function with default values
    my_example_component.build(
        my_example_component_config.electricity,
        my_example_component_config.capacity,
        my_example_component_config.initial_temperature,
    )
    log.information("Build variables with non_default values: ")
    log.information(f"electricity output = {my_example_component.electricity_output}")
    log.information(f"storage capacity = {my_example_component.capacity}")
    log.information(f"initial temperature = {my_example_component.initial_temperature}\n")
    assert my_example_component_config.capacity == my_example_component.capacity
    assert my_example_component_config.initial_temperature == my_example_component.initial_temperature

    # Test Simulation
    timestep = 10 * 60
    log.information(f"timestep = {timestep}")
    log.information(
        f"thermal energy delivered output [W]= {stsv.values[thermal_energy_delivered_output.global_index]}\n"
    )

    my_example_component.i_simulate(timestep, stsv, False)
    log.information("Output values after simulation: ")
    log.information(f"t_mC = {stsv.values[my_example_component.t_m_c.global_index]}")
    log.information(f"electricity outputC = {stsv.values[my_example_component.electricity_output_c.global_index]}")
    log.information(f"stored energyC = {stsv.values[my_example_component.stored_energy_c.global_index]}")
    log.information(f"output values = {stsv.values}")

    assert 50 == stsv.values[thermal_energy_delivered_output.global_index]
    assert 25 == stsv.values[my_example_component.t_m_c.global_index]
    assert 0 == stsv.values[my_example_component.electricity_output_c.global_index]
    assert 1626110.0999999999 == stsv.values[my_example_component.stored_energy_c.global_index]


@pytest.mark.base
def test_display_config_isolation() -> None:
    """Verify that omitting my_display_config creates independent instances.

    Regression test for mutable default argument: each call to __init__
    without an explicit my_display_config must receive its own
    DisplayConfig instance, not a shared one.
    """
    mysim: SimulationParameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=60)
    config = fft.sized_example_component_config()

    comp_a = example_component.ExampleComponent(my_simulation_parameters=mysim, config=config)
    comp_b = example_component.ExampleComponent(my_simulation_parameters=mysim, config=config)

    # Verify that my_display_config instances are distinct
    assert (
        comp_a.my_display_config is not comp_b.my_display_config
    ), "my_display_config must not be shared across instances"


@pytest.mark.base
def test_example_component_has_no_unread_time_correction_factor() -> None:
    """The example component carries no unread reciprocal-step attribute named as a correction.

    ``build`` used to store ``1 / seconds_per_timestep`` as ``time_correction_factor``,
    which nothing read and whose name hid both the reciprocal and its 1/s unit.
    """
    mysim: SimulationParameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    config = fft.sized_example_component_config()

    component = example_component.ExampleComponent(my_simulation_parameters=mysim, config=config)

    assert not hasattr(component, "time_correction_factor")


@pytest.mark.base
def test_the_default_capacity_resolves_to_the_literal_it_replaced() -> None:
    """The default config, resolved against the default building, still yields 5454.0 J/K.

    The capacity used to be written as ``45 * 121.2``. That product is now a law over one
    fact, so this is the assertion that keeps the change neutral for the default building --
    and it is a base test, because a claim about a number should not need a system setup to
    be checked.
    """
    config = fft.sized_example_component_config()
    assert config.capacity == 5454.0
    assert (
        config.capacity
        == example_component.ExampleComponentConfig.SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KELVIN_PER_M2
        * fft.DEFAULT_CONDITIONED_FLOOR_AREA_IN_M2
    )


@pytest.mark.base
def test_a_capacity_written_as_a_string_is_coerced_to_a_float() -> None:
    """``value_type=float`` types the wire value, so a JSON string never reaches arithmetic.

    Without it the field's own AUTO-aware decoder passes whatever the file said straight
    through, and ``concrete()`` would hand the component the string ``"5454.0"``.
    """
    written = {
        "component_id": {"name": "FromAFile"},
        "loadtype": "Heating",
        "unit": "W",
        "electricity": -1e3,
        "initial_temperature": 25.0,
        "capacity": "5454.0",
    }
    assert example_component.ExampleComponentConfig.from_dict(written).capacity == 5454.0
    with pytest.raises(ValueError, match="could not convert string to float"):
        example_component.ExampleComponentConfig.from_dict({**written, "capacity": "big"})


@pytest.mark.base
def test_capacity_is_described_as_a_sized_field() -> None:
    """The capacity field describes itself as derived, with its fact and its note.

    This is what a reader of ``hisim energy-system describe`` sees, and what the template
    claims a component's sizing looks like: the value is not a literal in the module but a
    law naming the fact it reads. The description is asserted structurally rather than by its
    rendered text -- the one place the rendering itself is pinned is the template's test.
    """
    description = describe_config(example_component.ExampleComponentConfig)
    capacity = next(field for field in description.sizable_fields if field.name == "capacity")
    assert capacity.facts_read == (("conditioned_floor_area_in_m2", "ONE"),)
    assert capacity.fields_read == ()
    assert capacity.kind is SizableFieldKind.LAW
    assert capacity.note is not None
    assert (
        str(example_component.ExampleComponentConfig.SPECIFIC_HEAT_CAPACITY_IN_JOULE_PER_KELVIN_PER_M2)
        in capacity.note
    )


@pytest.mark.base
def test_the_example_component_runs_inside_a_simulator(tmp_path: Path) -> None:
    """The example component survives a real run, which every other test here bypasses.

    The rest of this file calls ``i_simulate`` by hand, so for a long time nothing noticed
    that ``ExampleComponent`` did not implement ``i_prepare_simulation``: the ``Simulator``
    calls that hook on every component before the first timestep, and the base class raises
    ``NotImplementedError`` instead of doing nothing. A component copied from this file
    therefore died at the first thing a run does. One day at hourly resolution, with no
    post-processing option set, is enough to reach that hook and finish.
    """
    my_simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    my_simulation_parameters.result_directory = str(tmp_path / "results")
    assert not my_simulation_parameters.post_processing_options

    my_sim: Simulator = Simulator(
        module_directory=str(tmp_path),
        module_filename="example_component_in_a_simulator",
        my_simulation_parameters=my_simulation_parameters,
    )
    my_sim.declare_setup_kind(SetupKind.DEMO)
    my_sim.set_simulation_parameters(my_simulation_parameters)
    my_sim.add_component(
        example_component.ExampleComponent(
            config=fft.sized_example_component_config(), my_simulation_parameters=my_simulation_parameters
        )
    )

    my_sim.run_all_timesteps()

    assert len(my_sim.results_data_frame) == my_simulation_parameters.timesteps == 24
