"""Tests for the two simulation parameters that say where the LoadProfileGenerator's households are computed."""

import json
import pathlib
import sys
import traceback
from typing import Any

import pytest

from hisim import hisim_main
from hisim.energy_system.errors import EnergySystemFormatError
from hisim.energy_system.executor import SimulationParametersReader
from hisim.energy_system.parameters_format import ParameterFileWriter, ParameterNormalisation
from hisim.loadtypes import LpgSourceKind
from hisim.simulationparameters import LpgServiceSettingsError, SimulationParameters
from tests.lpg_session import LpgSession

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Files:
    """Simulation-parameters files of one day."""

    @staticmethod
    def read(folder: pathlib.Path, *lines: str) -> SimulationParameters:
        """Write a file with extra lines and read it as a run does."""
        path = folder / "day.simulation.yaml"
        day = ('start_date: "2021-01-01T00:00:00"', 'end_date: "2021-01-02T00:00:00"', "seconds_per_timestep: 900")
        path.write_text("\n".join((*day, *lines)) + "\n", encoding="utf-8")
        return SimulationParametersReader.read(path)


def test_a_run_that_says_nothing_computes_locally(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a plain run that needs a key. The test session sets another default for itself (``tests/lpg_session.py``)."""
    monkeypatch.setattr(SimulationParameters, "DEFAULT_LPG_SOURCE", LpgSession.SHIPPED_DEFAULT_SOURCE)
    parameters = Files.read(tmp_path)

    assert parameters.lpg_source is LpgSourceKind.LOCAL_PYLPG
    assert parameters.lpg_service_address == "https://its11205.its.kfa-juelich.de/renoapi"


def test_the_default_source_is_read_when_the_parameters_are_built(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the default bound at import, so that a test session could not set the service for all its runs."""
    for source in LpgSourceKind:
        monkeypatch.setattr(SimulationParameters, "DEFAULT_LPG_SOURCE", source)
        assert SimulationParameters.one_day_only(year=2021).lpg_source is source


def test_a_file_names_the_source_and_the_address(tmp_path: pathlib.Path) -> None:
    """Catches a key of the parameters file that does not reach the run."""
    parameters = Files.read(tmp_path, "lpg_source: PYLPG_SERVICE", "lpg_service_address: unix:///run/renovisor/backend.sock")

    assert parameters.lpg_source is LpgSourceKind.PYLPG_SERVICE
    assert parameters.lpg_service_address == "unix:///run/renovisor/backend.sock"


class PythonSetup:
    """A Python setup without components and the ``*.simulation.json`` file it is run with."""

    @staticmethod
    def parameters(folder: pathlib.Path, monkeypatch: pytest.MonkeyPatch, **values: Any) -> SimulationParameters:
        """Return the parameters ``hisim_main`` hands the setup function when the JSON file holds the values."""
        monkeypatch.setattr(sys, "path", list(sys.path))  # hisim_main adds the setup's folders and leaves them there
        setup = folder / "setup_without_components.py"
        setup.write_text("def setup_function(my_sim, my_simulation_parameters=None):\n    my_sim.received = my_simulation_parameters\n", encoding="utf-8")
        day = {"start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00", "seconds_per_timestep": 900}
        file = folder / "day.simulation.json"
        file.write_text(json.dumps({**day, **values}), encoding="utf-8")
        parameters = getattr(hisim_main.initialize_from_python(str(setup), my_simulation_parameters=str(file)), "received")
        assert isinstance(parameters, SimulationParameters)
        return parameters


def test_the_json_file_of_a_python_setup_names_the_source_too(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the name of a source accepted in a YAML file only: a JSON file is handed over value by value."""
    assert PythonSetup.parameters(tmp_path, monkeypatch, lpg_source="PYLPG_SERVICE").lpg_source is LpgSourceKind.PYLPG_SERVICE
    with pytest.raises(LpgServiceSettingsError, match=r"must be one of \['LOCAL_PYLPG', 'PYLPG_SERVICE'\], not 'UTSP'"):
        PythonSetup.parameters(tmp_path, monkeypatch, lpg_source="UTSP")


@pytest.mark.parametrize("source", ["", "pylpg_service", 1, ["LOCAL_PYLPG"]])
def test_only_a_member_or_its_exact_name_is_a_source(source: Any) -> None:
    """Catches a guess at what a misspelt name means, or an error that does not list the names."""
    assert SimulationParameters.validated_lpg_source("LOCAL_PYLPG") is LpgSourceKind.LOCAL_PYLPG
    assert SimulationParameters.validated_lpg_source(LpgSourceKind.PYLPG_SERVICE) is LpgSourceKind.PYLPG_SERVICE
    with pytest.raises(LpgServiceSettingsError, match="LOCAL_PYLPG.*PYLPG_SERVICE"):
        SimulationParameters.validated_lpg_source(source)


@pytest.mark.parametrize(
    "line",
    ["lpg_source: UTSP", "lpg_source: 1", "lpg_source: [LOCAL_PYLPG]", "lpg_service_address: http://host/renoapi", "lpg_service_address: 5"],
)
def test_an_unusable_source_or_address_refuses_the_file(tmp_path: pathlib.Path, line: str) -> None:
    """Catches a typo that would surface only when a household is missing in the cache."""
    with pytest.raises(EnergySystemFormatError, match=line.split(":", maxsplit=1)[0]):
        Files.read(tmp_path, line)


@pytest.mark.parametrize(
    "address",
    [
        "", "host/renoapi", "http://host/renoapi", "https:///renoapi", "https://a-secret@host/renoapi", "https://host/renoapi?key=a-secret",
        "https://host/renoapi?", "https://host/renoapi#a-secret", "https://host:a-secret/renoapi", "https://host:0/renoapi", "https://[a-secret/renoapi",
        "https://host/reno api", " https://host/renoapi", "https://host/renoapi\n", "https://h\u00f6st/renoapi", "https:renoapi", "ftp://host/renoapi",
        "unix://run/x.sock", "unix://", "unix:///", "unix:///run/x.sock?key=a-secret", 5, b"https://host/renoapi",
    ],
)
def test_an_address_hisim_would_not_send_a_request_to_is_refused_without_repeating_it(address: Any) -> None:
    """Catches the key sent unencrypted, or a secret written into the address and from there into an error."""
    with pytest.raises(LpgServiceSettingsError, match="must be https://host/prefix or unix:///path") as refusal:
        SimulationParameters.validated_lpg_service_address(address)
    assert "a-secret" not in "".join(traceback.format_exception(refusal.value))


@pytest.mark.parametrize("address", ["https://host", "https://host:8443/renoapi/", "https://[::1]/renoapi", "unix:///run/user@1000/x.sock"])
def test_an_address_hisim_can_use_is_kept_as_it_is(address: str) -> None:
    """Catches a check that refuses a port, an IPv6 host or a path the service may well have."""
    assert SimulationParameters.validated_lpg_service_address(address) == address


def test_the_source_is_part_of_no_key_and_of_no_written_file() -> None:
    """Catches two runs with the same results told apart by where their households were computed."""
    plain = SimulationParameters.one_day_only(year=2021)
    service = SimulationParameters(plain.start_date, plain.end_date, 60, lpg_source=LpgSourceKind.PYLPG_SERVICE, lpg_service_address="unix:///x.sock")

    assert service.get_unique_key() == plain.get_unique_key()
    assert ParameterNormalisation.normalise(service) == ParameterNormalisation.normalise(plain)
    assert "lpg" not in ParameterFileWriter.text(ParameterNormalisation.normalise(service))
    assert {"lpg_source", "lpg_service_address"} <= set(ParameterNormalisation.IGNORED_FIELDS)
