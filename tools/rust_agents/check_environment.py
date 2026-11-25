#!/usr/bin/env python3
"""Check that a HiSim Rust-agent container has everything a conversion needs, and say what is missing.

Run inside the container (``hisim-agent-check``; ``build_image.py`` runs it after every build).
``--smoke`` also builds a minimal PyO3 module with maturin and imports it, which needs crates.io;
``--model`` also asks the configured model endpoint for its model list.
Exit code 0 when every check passed, 1 otherwise.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import urllib.request
from pathlib import Path
from typing import List, Tuple

PYTHON_MODULES = ["numpy", "pandas", "pvlib", "hplib", "pylpg", "pytest", "xdist", "hypothesis", "maturin"]
COMMANDS = [
    ["rustc", "--version"],
    ["cargo", "--version"],
    ["cargo", "clippy", "--version"],
    ["cargo", "fmt", "--version"],
    ["cargo", "nextest", "--version"],
    ["rust-analyzer", "--version"],
    ["maturin", "--version"],
    ["node", "--version"],
    ["pi", "--version"],
    ["git", "--version"],
    ["rg", "--version"],
]

SMOKE_CARGO_TOML = textwrap.dedent(
    """\
    [package]
    name = "hisim_agent_smoke"
    version = "0.1.0"
    edition = "2021"

    [lib]
    crate-type = ["cdylib"]

    [dependencies]
    pyo3 = { version = "0.27", features = ["extension-module"] }
    """
)
SMOKE_LIB_RS = textwrap.dedent(
    """\
    use pyo3::prelude::*;

    #[pyfunction]
    fn add(a: f64, b: f64) -> f64 {
        a + b
    }

    #[pymodule]
    fn hisim_agent_smoke(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(add, m)?)?;
        Ok(())
    }
    """
)


def run(command: List[str], cwd: Path | None = None) -> Tuple[bool, str]:
    """Run a command and return whether it succeeded and its first output line."""
    try:
        result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=900, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    output = (result.stdout or result.stderr).strip()
    if result.returncode != 0:
        return False, (result.stderr or result.stdout).strip()[-2000:]
    return True, output.splitlines()[0] if output else ""


def check_python() -> List[Tuple[str, bool, str]]:
    """Import every module a conversion and a golden run need."""
    results = [("python", True, sys.version.split()[0])]
    for module in PYTHON_MODULES:
        ok, detail = run([sys.executable, "-c", f"import {module}; print(getattr({module}, '__version__', 'ok'))"])
        results.append((f"python: {module}", ok, detail))
    if Path("/workspace/hisim").is_dir():
        ok, detail = run([sys.executable, "-c", "import hisim.simulator, hisim.renovisor.run; print('ok')"])
        results.append(("python: hisim from /workspace", ok, detail))
    else:
        results.append(("python: hisim from /workspace", True, "skipped, no worktree mounted"))
    root = os.environ.get("HISIM_LPG_BINARY_ROOT", "")
    simengines = list(Path(root).glob("*/LPG_linux/simengine2")) if root else []
    results.append(("LoadProfileGenerator binary", bool(simengines), str(simengines[0]) if simengines else f"none under '{root}'"))
    return results


def check_smoke() -> Tuple[str, bool, str]:
    """Build a one-function PyO3 module with maturin into a scratch virtualenv and call it."""
    with tempfile.TemporaryDirectory() as scratch:
        crate = Path(scratch) / "smoke"
        (crate / "src").mkdir(parents=True)
        (crate / "Cargo.toml").write_text(SMOKE_CARGO_TOML, encoding="utf-8")
        (crate / "src" / "lib.rs").write_text(SMOKE_LIB_RS, encoding="utf-8")
        (crate / "pyproject.toml").write_text(
            '[build-system]\nrequires = ["maturin"]\nbuild-backend = "maturin"\n\n[project]\nname = "hisim_agent_smoke"\nversion = "0.1.0"\n',
            encoding="utf-8",
        )
        ok, detail = run(["maturin", "build", "--release", "--out", str(Path(scratch) / "wheels")], cwd=crate)
        if not ok:
            return "smoke: maturin build of a PyO3 module", False, detail
        wheel = next((Path(scratch) / "wheels").glob("*.whl"))
        target = Path(scratch) / "site"
        ok, detail = run([sys.executable, "-m", "pip", "install", "--no-deps", "--target", str(target), str(wheel)])
        if not ok:
            return "smoke: install the wheel", False, detail
        ok, detail = run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(target)!r}); import hisim_agent_smoke as m; print(m.add(1.5, 2.25))"])
        return "smoke: maturin build and import of a PyO3 module", ok and detail == "3.75", detail


def check_model() -> Tuple[str, bool, str]:
    """Ask the model endpoint Pi is configured for which models it serves."""
    url = os.environ.get("HISIM_AGENT_MODEL_URL", "http://host.docker.internal:8000/v1").rstrip("/") + "/models"
    wanted = os.environ.get("HISIM_AGENT_MODEL_ID", "deepseek-v4.1-flash")
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            served = [m["id"] for m in json.load(response)["data"]]
    except (OSError, ValueError, KeyError) as error:
        return f"model endpoint {url}", False, str(error)
    return f"model endpoint {url}", wanted in served, f"serves {served}, wanted {wanted}"


def main() -> int:
    """Run the checks and print one line per check."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--smoke", action="store_true", help="also build and import a PyO3 module (needs crates.io)")
    parser.add_argument("--model", action="store_true", help="also query the model endpoint")
    arguments = parser.parse_args()
    results = check_python()
    for command in COMMANDS:
        ok, detail = run(command)
        results.append((" ".join(command[:-1]), ok, detail))
    if arguments.smoke:
        results.append(check_smoke())
    if arguments.model:
        results.append(check_model())
    width = max(len(name) for name, _, _ in results)
    for name, ok, detail in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name:<{width}}  {detail}")
    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed" + (f"; failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
