"""Record what hplib's ``get_parameters`` returns, as the bits the Rust heat pump must reproduce: ``hplib_cases.json``.

The heat pump builds hplib's model with ``hpl.get_parameters(model, group_id, t_in, t_out, p_th)``, all four numbers
whole (``MoreAdvancedHeatPumpHPLib.__init__``). For the model ``"Generic"`` hplib fits the reference thermal power by
``scipy.optimize.leastsq`` (MINPACK's ``lmdif``) over its own ``simulate``, and derives the reference electrical power,
COP and, for air/water, the cooling reference from it; for a named model it reads the model's first row of
``hplib_database.csv``. This script records both: the generic fit over a sample of the whole-number domain (every
group, a dense band of the household cases, the edges, random cases), each result as ``float.hex`` or the refusal's
class and message, and every named model's fields that ``hplib.HeatPump.__init__`` reads.

Run it in the agent image, from the repository root::

    docker run --rm -v "$PWD:/workspace" -w /workspace hisim-rust-agent:latest \\
        python tools/rust_agents/tasks/heat_pump/make_hplib_cases.py
"""

import json
import math
import random
from importlib import metadata
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
from hplib import hplib as hpl

#: The fields of ``get_parameters``' frame the generic fit changes.
GENERIC_FIELDS = ("P_th_h_ref [W]", "P_el_h_ref [W]", "COP_ref", "P_th_c_ref [W]", "P_el_c_ref [W]", "EER_ref")

#: The fields ``hplib.HeatPump.__init__`` reads, beside the two reference powers.
MODEL_FIELDS = (
    "Group",
    "p1_P_el_h [1/°C]", "p2_P_el_h [1/°C]", "p3_P_el_h [-]", "p4_P_el_h [1/°C]",
    "p1_COP [-]", "p2_COP [-]", "p3_COP [-]", "p4_COP [-]",
    "P_el_h_ref [W]", "P_th_h_ref [W]",
    "p1_EER [-]", "p2_EER [-]", "p3_EER [-]", "p4_EER [-]",
    "p1_P_el_c [1/°C]", "p2_P_el_c [1/°C]", "p3_P_el_c [-]", "p4_P_el_c [1/°C]",
    "P_el_c_ref [W]",
)

OUT = Path(__file__).parent / "hplib_cases.json"


def bits(value: Any) -> str:
    """Return a number's exact bits, ``float.hex``; a NaN is spelled ``nan``."""
    number = float(np.asarray(value).reshape(-1)[0])
    return "nan" if math.isnan(number) else number.hex()


def generic_inputs() -> List[Tuple[int, int, int, int]]:
    """Return the (group, t_in, t_out, p_th) cases of the generic fit, deterministic."""
    cases = set()
    # The household band: air/water and brine/water at German design days, the usual flow temperatures and sizes.
    for group in (1, 2):
        for t_in in range(-18, -5, 2):
            for t_out in range(35, 71, 5):
                for p_th in (1500, 3000, 4999, 6000, 8000, 11136, 15000, 24000):
                    cases.add((group, t_in, t_out, p_th))
    # Every group at its edges: the smallest power, huge powers, cold and warm sources, low and high flows.
    for group in range(1, 7):
        for t_in in (-30, -15, -7, 0, 10, 20):
            for t_out in (20, 35, 52, 65, 80):
                for p_th in (1, 2, 999, 10000, 69900, 250000):
                    cases.add((group, t_in, t_out, p_th))
    generator = random.Random(20261130)
    while len(cases) < 4000:
        cases.add((generator.randint(1, 6), generator.randint(-30, 20), generator.randint(20, 80), generator.randint(1, 100000)))
    return sorted(cases)


def generic_case(group: int, t_in: int, t_out: int, p_th: int) -> Dict[str, Any]:
    """Return one generic fit's fields, or the refusal hplib raises."""
    case: Dict[str, Any] = {"group": group, "t_in": t_in, "t_out": t_out, "p_th": p_th}
    try:
        frame = hpl.get_parameters("Generic", group, t_in, t_out, p_th)
    except Exception as error:  # pylint: disable=broad-except  # the class is what is recorded
        case["error"] = type(error).__name__
        case["message"] = str(error)
        return case
    case["result"] = {field: bits(frame[field].array[0]) for field in GENERIC_FIELDS if field in frame.columns}
    return case


def model_cases() -> Dict[str, Dict[str, str]]:
    """Return every named model's fields as ``HeatPump.__init__`` reads them (its first row)."""
    database = hpl.load_database()
    models: Dict[str, Dict[str, str]] = {}
    for model in database["Model"].drop_duplicates():
        if model == "Generic":
            continue
        frame = hpl.get_parameters(model)
        models[str(model)] = {field: bits(frame[field].array[0]) for field in MODEL_FIELDS if field in frame.columns}
    return models


def main() -> None:
    """Write ``hplib_cases.json`` beside this script."""
    generic = [generic_case(*inputs) for inputs in generic_inputs()]
    document = {"hplib_version": metadata.version("hplib"), "generic": generic, "models": model_cases()}
    OUT.write_text(json.dumps(document, separators=(",", ":"), ensure_ascii=False) + "\n", encoding="utf-8")
    refused = sum("error" in case for case in generic)
    print(f"wrote {OUT}: {len(generic)} generic cases ({refused} refused), {len(document['models'])} named models")


if __name__ == "__main__":
    main()
