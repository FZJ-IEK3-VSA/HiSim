"""AC11.1: a calculation's outputs do not depend on which calculations ran before it in the process.

A reused container runs several RenoVisor calculations in one Python process. Four requests that
differ where the module caches are keyed -- country (two weather files and two TABULA rows),
generator (three recorded twins), with and without PV (pvlib), with and without a battery -- are
run in one process in the order A B C D, in the reverse order D C B A and in one shuffled order.
The two fixed orders run once with a cold cache directory and once with a warm one; the shuffled
order runs warm. Per request, the payload, the KPIs, the mapping report, the realized energy
system and the simulation log (normalized only for cold/warm cache lines, paths and measured
times) have to be identical in every order.

The log is compared because a warn-once flag that survives a calculation changes what the next
calculation logs: price-basis-year warnings (such as "No device cost data valid at simulation year
2019 for IE") are deduplicated on the active calculation's ``WriteGuard`` instance so each
calculation emits its own warnings once. The four contract files alone carry no warn-once line, so
they cannot detect a cross-calculation warning leak.

Known gaps, both outside this bead and tracked in ``.beads/issues.jsonl``:

* ``hisim-wec7`` (*The Netherlands has no cost database: NL requests translate but cannot be
  priced*): ``NL`` has a weather station and a TABULA typology, but ships no cost database rows
  and no legacy emission factors. The test supplies an ``NL`` copy of the shipped ``IE`` cost
  rows in a temporary cost database and registers ``NL`` as a legacy placeholder country for the
  duration of the test; neither is production data and both are restored afterwards.
* ``hisim-placeholder-country-factors-leak-6f2b`` (*A runtime call to
  PlaceholderCountryFactors.register leaks into process-wide legacy cost tables across
  calculations*): ``PlaceholderCountryFactors.register`` mutates two module-level tables and
  a class registry; the test restores them with ``monkeypatch`` rather than calling that production
  registration, so this test does not add the state it is checking for.

Both gaps are listed here rather than silently worked around; the test has no known failure.
"""

from __future__ import annotations

import copy
import json
import random
import re
import shutil
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Tuple

import pytest
import yaml

from hisim import log
from hisim.caching import CacheSettings
from hisim.components import configuration
from hisim.energy_system.audit import AuditWriter
from hisim.energy_system.comments import AnnotatedEmitter
from hisim.energy_system.executor import PARAMETERS_FILENAME, run_energy_system
from hisim.postprocessing.kpi_computation.kpi_address import ALL_KPIS_FILE_NAME
from hisim.renovisor.contract import ContractFiles
from hisim.simulationparameters import SimulationParameters
from hisim.renovisor.run import Calculation, EnergySystemSimulationRunner, ExitCode, Outputs
from hisim.renovisor.simulation import Period

pytestmark = pytest.mark.system_setups

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
BASE_FILES = REPOSITORY_ROOT / "energy_systems"
COST_DATABASE = REPOSITORY_ROOT / "hisim" / "cost_database"
PLAIN_PARAMETERS = REPOSITORY_ROOT / "simulation_parameters" / "one_day_15min_plain.simulation.yaml"
PLAIN_SYSTEMS = (
    REPOSITORY_ROOT / "energy_systems" / "simple_system_setup_one.energy_system.yaml",
    REPOSITORY_ROOT / "energy_systems" / "basic_household.energy_system.yaml",
)

#: The four requests, named in the order the first set runs.
REQUEST_NAMES: Tuple[str, ...] = ("A", "B", "C", "D")
FORWARD = REQUEST_NAMES
REVERSE = tuple(reversed(REQUEST_NAMES))
SHUFFLE_SEED = 20260926

#: The files the contract says a caller collects, plus the realized energy system.
CONTRACT_FILES: Tuple[str, ...] = (
    Outputs.RESULT,
    Outputs.MAPPING_REPORT,
    f"{Outputs.RESULTS_DIRECTORY}/{ALL_KPIS_FILE_NAME}",
    AnnotatedEmitter.RECORD_FILENAME,
)
#: The records and numeric KPIs a plain energy-system run writes.
PLAIN_FILES: Tuple[str, ...] = (
    AuditWriter.CONNECTIONS_FILENAME,
    AuditWriter.AUDIT_FILENAME,
    AnnotatedEmitter.RECORD_FILENAME,
    PARAMETERS_FILENAME,
    ALL_KPIS_FILE_NAME,
)

#: Fields that describe the machine and the moment of a run, not the calculation. Timestamps, the
#: result directory's own path and measured run time may differ between two identical calculations.
#: None of them is present in the four compared files today; the normalizer removes them should a
#: future payload add one. Paths are replaced separately, before the JSON is parsed.
VOLATILE_JSON_FIELDS: FrozenSet[str] = frozenset(
    {
        "generated_at",
        "created_at",
        "timestamp",
        "result_directory",
        "cache_directories",
        "run_time_in_seconds",
        "simulation_duration_in_seconds",
    }
)
#: Log lines that legitimately differ. The first four say whether a content-keyed disk cache entry
#: was found, which depends on the order and on whether the cache is cold or warm; "took" is a
#: measured wall time; the azimuth warning is emitted only when the solar-gains cache missed.
VOLATILE_LOG_MARKERS: Tuple[str, ...] = (
    "cache hit",
    "cache miss",
    "Get PV results from cache",
    "filing it at",
    "took ",
    "window azimuth angle was set to 0 south",
)


def request_document(country: str, generator: str | None, with_pv: bool, with_battery: bool) -> Dict[str, Any]:
    """Return one request built from the vendored mockup, with the four cache keys varied."""
    document = copy.deepcopy(ContractFiles.request_mockup())
    document["home_inventory"]["location"]["country_code"] = country
    measures: List[Dict[str, Any]] = []
    if generator is not None:
        measures.append({"id": "heating_system", "options": {"type_of_system": generator}})
    if with_pv:
        measures.append(
            {
                "id": "photovoltaic_system",
                "options": {
                    "faces": [
                        {
                            "azimuth_in_degree": 180,
                            "tilt_in_degree": 30,
                            "used_area_in_percent": 72.0,
                            "power_in_watt": 12030,
                        }
                    ]
                },
            }
        )
    if with_battery:
        measures.append({"id": "battery_system", "options": {"capacity_in_kwh": 8}})
    document["package"]["measures"] = measures
    return document


def requests() -> Mapping[str, Dict[str, Any]]:
    """Return the four requests: two countries, three generator twins, PV and battery crossed."""
    return {
        "A": request_document("IE", None, with_pv=False, with_battery=False),
        "B": request_document("NL", "condensing_oil_heating", with_pv=True, with_battery=False),
        "C": request_document("IE", "air_source_heat_pump", with_pv=True, with_battery=True),
        "D": request_document("NL", "condensing_gas_heating", with_pv=False, with_battery=True),
    }


class RunnerWithNlCosts:
    """Runs the real energy system after pointing the cost engine at the test's NL rows.

    The backend's ``Calculation`` builds the economic parameters from the request's country, and the
    shipped database has no ``NL`` rows. The injected runner is an explicit collaborator of
    :class:`~hisim.renovisor.run.Calculation`, not a patch of production code: the simulation, its
    physics and its post-processing are the real ones.
    """

    def __init__(self, cost_database_path: Path) -> None:
        """Store the temporary cost database path."""
        self._cost_database_path = cost_database_path
        self._real = EnergySystemSimulationRunner()

    def run(self, energy_system_path: Path, parameters: SimulationParameters, record_directory: Path) -> None:
        """Attach the NL rows and run the translated file."""
        assert parameters.economic_parameters is not None, "the calculation attached no economic parameters"
        parameters.economic_parameters.cost_database_path = str(self._cost_database_path)
        self._real.run(energy_system_path, parameters, record_directory)


def cost_database_with_nl(directory: Path) -> Path:
    """Return a temporary copy of the shipped cost database with NL rows copied from IE.

    The copy keeps ``sources.json`` and the shared price paths, so the cost engine loads exactly the
    same database it loads in production apart from the country suffix of three files and the NL
    entry of the CO2 price paths.
    """
    target = directory / "cost_database"
    shutil.copytree(COST_DATABASE, target)
    for stem in ("devices", "energy_prices", "escalation_defaults"):
        shutil.copyfile(target / f"{stem}_IE.json", target / f"{stem}_NL.json")
    co2 = json.loads((target / "co2_price_paths.json").read_text(encoding="utf-8"))
    co2["countries"]["NL"] = copy.deepcopy(co2["countries"]["IE"])
    (target / "co2_price_paths.json").write_text(json.dumps(co2, indent=2), encoding="utf-8")
    return target


def enable_nl_legacy_factors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Register NL as a legacy placeholder country for this test only; monkeypatch restores the tables."""
    factors = configuration.PlaceholderCountryFactors
    monkeypatch.setitem(configuration.opex_techno_economic_parameters, "NL", factors.like(configuration.opex_techno_economic_parameters["DE"]))
    monkeypatch.setitem(configuration.capex_techno_economic_parameters, "NL", factors.like(configuration.capex_techno_economic_parameters["DE"]))
    monkeypatch.setattr(factors, "REGISTERED", factors.REGISTERED + ("NL",))


def without_volatile_fields(value: Any) -> Any:
    """Return a JSON value with the fields that describe the machine and the moment removed."""
    if isinstance(value, dict):
        return {key: without_volatile_fields(item) for key, item in value.items() if key not in VOLATILE_JSON_FIELDS}
    if isinstance(value, list):
        return [without_volatile_fields(item) for item in value]
    return value


def canonical_bytes(path: Path, temporary_root: Path, run_directory: Path) -> bytes:
    """Return comparable bytes of one JSON or text output, with paths and volatile fields removed."""
    text = path.read_text(encoding="utf-8")
    text = text.replace(str(run_directory), "<result-directory>").replace(str(temporary_root), "<temporary-directory>")
    if path.suffix == ".json":
        return json.dumps(without_volatile_fields(json.loads(text)), sort_keys=True, indent=2, ensure_ascii=False).encode("utf-8")
    return text.encode("utf-8")


def canonical_log(path: Path, temporary_root: Path, run_directory: Path) -> bytes:
    """Return comparable bytes of a simulation log, dropping only cache-state and timing lines and the time in front of each message."""
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if any(marker in line for marker in VOLATILE_LOG_MARKERS):
            continue
        line = re.sub(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} ", "", line)
        line = line.replace(str(run_directory), "<result-directory>").replace(str(temporary_root), "<temporary-directory>")
        lines.append(re.sub(r"\d+(?:\.\d+)?s\b", "<seconds>", line))
    return "\n".join(lines).encode("utf-8")


def shuffled_order() -> Tuple[str, ...]:
    """Return a third order, shuffled with a fixed seed so a failure is reproducible."""
    order = list(REQUEST_NAMES)
    random.Random(SHUFFLE_SEED).shuffle(order)
    return tuple(order)


@pytest.mark.system_setups
def test_the_same_renovisor_calculations_are_identical_in_every_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A calculation's four outputs and its warn-once log lines do not depend on what ran before it."""
    # Earlier tests on the same pytest-xdist worker may call ``log.information(...)`` outside a
    # simulation, leaving lines in the process-wide ``log.logger.log_buffer`` that would flush
    # only into ``cold_forward:A``'s log.
    log.logger.reset()
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path / "environment_cache"))
    enable_nl_legacy_factors(monkeypatch)
    cost_database = cost_database_with_nl(tmp_path)
    documents = requests()

    results: Dict[str, Dict[str, bytes]] = {}

    def run_set(label: str, order: Tuple[str, ...], cache: Path, collect: bool = True) -> None:
        """Run one order into its own output directories and collect each request's comparable files."""
        for name in order:
            directory = tmp_path / label / name
            directory.mkdir(parents=True, exist_ok=True)
            request_path = tmp_path / label / f"{name}.json"
            request_path.write_text(json.dumps(documents[name], indent=2), encoding="utf-8")
            code = Calculation(
                request_path=request_path,
                output_directory=directory,
                period=Period.ONE_DAY_15MIN,
                base_files_directory=BASE_FILES,
                cache_directory=cache,
                simulation_runner=RunnerWithNlCosts(cost_database),
            ).run()
            assert code == ExitCode.FINISHED, f"{label}/{name} exited {code!r}: {sorted(path.name for path in directory.iterdir())}"
            if collect:
                files = {relative: canonical_bytes(directory / relative, tmp_path, directory) for relative in CONTRACT_FILES}
                files["log"] = canonical_log(directory / Outputs.RESULTS_DIRECTORY / "hisim_simulation.log", tmp_path, directory)
                results[f"{label}:{name}"] = files

    third_order = shuffled_order()
    assert third_order not in (FORWARD, REVERSE), "the shuffled order has to be a third order"
    warm_cache = tmp_path / "warm_cache"
    # The cold orders come first, so the first calculation of the process starts with empty
    # warn-once flags. A reset that is missing then shows up immediately in the second order's logs.
    run_set("cold_forward", FORWARD, tmp_path / "cold_forward_cache")
    run_set("cold_reverse", REVERSE, tmp_path / "cold_reverse_cache")
    # One uncompared set fills the shared cache; every warm order then finds the same entries.
    run_set("warm_seed", FORWARD, warm_cache, collect=False)
    run_set("warm_forward", FORWARD, warm_cache)
    run_set("warm_reverse", REVERSE, warm_cache)
    run_set("warm_shuffled", third_order, warm_cache)

    reference = {name: results[f"cold_forward:{name}"] for name in REQUEST_NAMES}
    for label, files in sorted(results.items()):
        name = label.split(":", 1)[1]
        if label == f"cold_forward:{name}":
            continue
        for relative, expected in reference[name].items():
            assert files[relative] == expected, f"{label} differs from cold_forward:{name} in {relative}"


@pytest.mark.system_setups
def test_two_plain_energy_systems_are_identical_in_both_orders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scope is not RenoVisor's alone: two energy-system files run twice in each order in one process, comparing KPIs too."""
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(tmp_path / "plain_cache"))
    params = yaml.safe_load(PLAIN_PARAMETERS.read_text(encoding="utf-8"))
    params["post_processing_options"] = ["COMPUTE_KPIS", "WRITE_KPIS_TO_JSON"]
    plain_with_kpis = tmp_path / "one_day_15min_kpis.simulation.yaml"
    plain_with_kpis.write_text(yaml.safe_dump(params, sort_keys=False), encoding="utf-8")

    outputs: Dict[str, Dict[str, bytes]] = {}
    for label, order in (("forward", (0, 1, 0, 1)), ("reverse", (1, 0, 1, 0))):
        occurrence: Dict[int, int] = {}
        for position, system_index in enumerate(order):
            run_number = occurrence.get(system_index, 0)
            occurrence[system_index] = run_number + 1
            directory = tmp_path / label / str(position)
            run_energy_system(PLAIN_SYSTEMS[system_index], plain_with_kpis, result_directory=str(directory))
            assert (directory / "finished.flag").is_file(), f"{label}/{position} did not finish"
            outputs[f"{label}:{system_index}:{run_number}"] = {
                relative: canonical_bytes(directory / relative, tmp_path, directory) for relative in PLAIN_FILES
            }
    for key, files in outputs.items():
        system_text = key.split(":", 2)[1]
        if key == f"forward:{system_text}:0":
            continue
        reference = outputs[f"forward:{system_text}:0"]
        assert files == reference, f"{key} differs from the first run of the same energy system"
