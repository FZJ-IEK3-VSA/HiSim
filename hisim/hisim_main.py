"""Main CLI entry point for running declarative HiSim energy-system files."""
import argparse
import os
import warnings
from typing import Optional

from dotenv import load_dotenv

try:
    from hisim import log
    from hisim.economics.tariffs import DatabaseTariffResolver
    from hisim.energy_system.executor import SimulationParametersReader, run_energy_system
except ModuleNotFoundError as error:
    raise ModuleNotFoundError(
        "Could not import HiSim modules. "
        "It may not be installed in the current Python environment.\n\n"
        "If you already installed HiSim locally with 'pip install -e .', "
        "make sure you are using the same virtual environment/interpreter.\n\n"
        "If you recently updated the repository via 'git pull', new dependencies "
        "may have been added. Try re-running 'pip install -e .' from the HiSim "
        "root directory to install any missing packages."
    ) from error

load_dotenv()

__authors__: str = "Valentin Janser"
__credits__: list[str] = ["Noah Pflugradt", "Katharina Rieck"]
__maintainer__: str = "Valentin Janser"
__email__: str = "v.janser@fz-juelich.de"


class EnergySystemMode:
    """The file names that select the declarative energy-system mode of this entry point.

    HiSim's command line dispatches on the first argument's suffix and on nothing else, so this
    mode is defined by the two suffixes below and by no flag. The compound suffix is what
    makes the dispatch unambiguous: a plain ``.yaml`` first argument stays unclaimed, because the
    simulation-parameters files carry that suffix too and one of them handed over by mistake
    should be reported as such rather than parsed as a household.

    The accepted parameter suffixes are taken from the reader that will actually read the file,
    so the check here and the parse there can never disagree about what is readable.
    """

    #: Suffixes of an energy-system file.
    SUFFIXES: tuple[str, ...] = (".energy_system.yaml", ".energy_system.yml")

    #: Suffixes a simulation-parameters file may carry in this mode.
    PARAMETER_SUFFIXES: tuple[str, ...] = (
        SimulationParametersReader.YAML_SUFFIXES + (SimulationParametersReader.JSON_SUFFIX,)
    )


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments for HiSim execution."""
    description = (
        "ETHOS.HiSim --- Household Infrastructure and Building Simulator\n\n"
        "ETHOS.HiSim allows simulating and analyzing household scenarios "
        "and building systems, integrating load profiles generation of "
        "electricity consumption/generation, heating demand, "
        "and smart strategies of modern components, such as heat pump, "
        "battery, electric vehicle or thermal energy storage."
    )

    parser = argparse.ArgumentParser(
        prog="python hisim_main.py",
        description=description,
        formatter_class=argparse.RawTextHelpFormatter,
    )

    parser.add_argument(
        "inputs",
        nargs="+",
        help=(
            "Energy-system mode:\n"
            "  <household.energy_system.yaml> <simulation_params.{yaml,json}>"
        ),
    )

    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> dict[str, Optional[str]]:
    """Validate command-line arguments for energy-system execution.

    Args:
        args: Parsed arguments from ``parse_args``.

    Returns:
        A dictionary containing ``mode="energy_system"``, ``energy_system`` (path to the
        ``*.energy_system.yaml`` file), and ``simulation`` (path to the ``*.simulation.yaml``
        or ``*.simulation.json`` file).

    Raises:
        ValueError: If the arguments do not match energy-system mode or have invalid suffixes.
        FileNotFoundError: If a required input file does not exist.
    """
    inputs = args.inputs

    if inputs[0].endswith(EnergySystemMode.SUFFIXES):
        if len(inputs) != 2:
            raise ValueError(
                "The energy-system mode takes exactly 2 files:\n"
                "  <household.energy_system.yaml> <simulation_params.yaml|json>"
            )
        energy_system, simulation = inputs
        if not simulation.endswith(EnergySystemMode.PARAMETER_SUFFIXES):
            raise ValueError(
                "Invalid simulation-parameters file in energy-system mode (must end in "
                f"{' or '.join(EnergySystemMode.PARAMETER_SUFFIXES)}): {simulation}"
            )
        for path in inputs:
            if not os.path.isfile(path):
                raise FileNotFoundError(f"File not found: {path}")

        return {
            "mode": "energy_system",
            "energy_system": energy_system,
            "simulation": simulation,
        }

    raise ValueError(
        "First argument must be an energy-system file "
        f"(*{' or *'.join(EnergySystemMode.SUFFIXES)})."
    )


def get_required_config_value(config: dict[str, Optional[str]], key: str) -> str:
    """Return a required command-line config value.

    Args:
        config: The config dict produced by ``validate_args``.
        key: The key to look up in *config*.

    Returns:
        The non-``None`` string value stored under *key*.

    Raises:
        ValueError: If the value under *key* is ``None``.
    """
    value = config[key]
    if value is None:
        raise ValueError(f"Missing required command-line argument: {key}")
    return value


def main_cli() -> None:
    """Main function for command-line execution of HiSim in energy-system mode."""
    args = parse_args()
    config = validate_args(args)

    # Suppress warnings (e.g., from pvlib)
    warnings.filterwarnings("ignore")

    energy_system = get_required_config_value(config, "energy_system")
    simulation = get_required_config_value(config, "simulation")
    log.information(f"Running energy system {energy_system} with simulation parameters {simulation}")
    run_energy_system(energy_system, simulation, tariff_resolver=DatabaseTariffResolver())


if __name__ == "__main__":
    main_cli()
