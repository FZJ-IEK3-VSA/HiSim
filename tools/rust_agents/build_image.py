#!/usr/bin/env python3
"""Build the container image the local coding agents convert HiSim components to Rust in.

Two stages, both with ``docker build``:

1. **The base image** from the repository's ``Dockerfile.test``: HiSim's whole Python environment
   (``requirements.txt``) and the preinstalled LoadProfileGenerator, the same image CI tests on.
   Its build context is a scratch directory holding only the five files that Dockerfile copies,
   so the repository's ~300 MB of input data is never sent to the daemon.
2. **The agent image** from ``tools/rust_agents/Dockerfile`` on top of it: Rust, clippy, rustfmt,
   rust-analyzer, cargo-nextest, maturin, hypothesis, Node and the Pi agent harness, an
   unprivileged ``agent`` user with the host user's uid and gid, and the entrypoint that writes
   Pi's model configuration.

Then it runs ``hisim-agent-check`` in the new image with this repository mounted, which imports
HiSim and every tool and fails the build when one is missing.

Needs only Python 3.9+, git and Docker on the host. The pinned versions live in the two
Dockerfiles; an option here overrides one for a single build.

Examples::

    python tools/rust_agents/build_image.py                      # both stages and the check
    python tools/rust_agents/build_image.py --smoke --model      # plus a PyO3 build and the endpoint
    python tools/rust_agents/build_image.py --skip-base          # reuse an existing base image
    python tools/rust_agents/build_image.py --pi-version 1.6.1   # try another Pi
    python tools/rust_agents/build_image.py --dry-run            # print the commands only
"""

import argparse
import datetime
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List

REPOSITORY = Path(__file__).resolve().parents[2]
AGENT_CONTEXT = Path(__file__).resolve().parent
BASE_DOCKERFILE = REPOSITORY / "Dockerfile.test"
# The files Dockerfile.test copies; keep in step with its COPY lines (checked below).
BASE_CONTEXT_FILES = ["requirements.txt", "setup.py", "setup.cfg", "pyproject.toml", "README.md"]

# Build options that map one-to-one onto ARGs of tools/rust_agents/Dockerfile.
VERSION_ARGUMENTS = {
    "rust_toolchain": "RUST_TOOLCHAIN",
    "node_image": "NODE_IMAGE",
    "maturin_version": "MATURIN_VERSION",
    "nextest_version": "NEXTEST_VERSION",
    "pi_version": "PI_VERSION",
    "hypothesis_version": "HYPOTHESIS_VERSION",
}


def run(command: List[str], dry_run: bool) -> None:
    """Print a command, then run it unless this is a dry run; stop the script when it fails."""
    print("+ " + " ".join(shlex.quote(part) for part in command), flush=True)
    if dry_run:
        return
    result = subprocess.run(command, check=False)
    if result.returncode != 0:
        sys.exit(f"build_image.py: the command above failed with exit code {result.returncode}")


def git_revision() -> str:
    """Return the commit the repository is at, with ``-dirty`` when it has uncommitted changes."""
    def git(*arguments: str) -> str:
        result = subprocess.run(["git", "-C", str(REPOSITORY), *arguments], capture_output=True, text=True, check=False)
        return result.stdout.strip()

    revision = git("rev-parse", "--short=12", "HEAD") or "unknown"
    return revision + ("-dirty" if git("status", "--porcelain") else "")


def check_base_context_files() -> None:
    """Fail early when Dockerfile.test copies a file this script does not put into its context."""
    copied = []
    for line in BASE_DOCKERFILE.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if parts[:1] == ["COPY"] and not any(part.startswith("--from") for part in parts):
            copied.append(parts[1])
    missing = sorted(set(copied) - set(BASE_CONTEXT_FILES))
    if missing:
        sys.exit(f"build_image.py: Dockerfile.test copies {missing}, which BASE_CONTEXT_FILES does not list")


def build_base(arguments: argparse.Namespace) -> None:
    """Build the base image from Dockerfile.test in a context of only the files it copies."""
    check_base_context_files()
    with tempfile.TemporaryDirectory(prefix="hisim-base-context-") as context:
        for name in BASE_CONTEXT_FILES:
            shutil.copy2(REPOSITORY / name, Path(context) / name)
        shutil.copy2(BASE_DOCKERFILE, Path(context) / "Dockerfile")
        command = ["docker", "build", "-t", arguments.base_tag, "--label", f"org.opencontainers.image.revision={git_revision()}"]
        if arguments.no_cache:
            command.append("--no-cache")
        if arguments.pull:
            command.append("--pull")
        run(command + [context], arguments.dry_run)


def build_agent(arguments: argparse.Namespace) -> None:
    """Build the agent image on top of the base image."""
    build_arguments: Dict[str, str] = {
        "BASE_IMAGE": arguments.base_tag,
        "AGENT_UID": str(arguments.uid),
        "AGENT_GID": str(arguments.gid),
    }
    for option, name in VERSION_ARGUMENTS.items():
        value = getattr(arguments, option)
        if value:
            build_arguments[name] = value
    command = ["docker", "build", "-t", arguments.tag]
    for name, value in build_arguments.items():
        command += ["--build-arg", f"{name}={value}"]
    command += [
        "--label", f"org.opencontainers.image.revision={git_revision()}",
        "--label", f"org.opencontainers.image.created={datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')}",
        "--label", "org.opencontainers.image.description=HiSim Rust-conversion agent (tools/rust_agents)",
    ]
    if arguments.no_cache:
        command.append("--no-cache")
    run(command + [str(AGENT_CONTEXT)], arguments.dry_run)


def check_image(arguments: argparse.Namespace) -> None:
    """Run the environment check in the new image with this repository mounted read-only."""
    command = [
        "docker", "run", "--rm",
        "--add-host=host.docker.internal:host-gateway",
        "-v", f"{REPOSITORY}:/workspace:ro",
    ]
    if arguments.model_url:
        command += ["-e", f"HISIM_AGENT_MODEL_URL={arguments.model_url}"]
    command += [arguments.tag, "hisim-agent-check"]
    if arguments.smoke:
        command.append("--smoke")
    if arguments.model:
        command.append("--model")
    run(command, arguments.dry_run)


def parse_arguments() -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", default="hisim-rust-agent:latest", help="name of the agent image (default: %(default)s)")
    parser.add_argument("--base-tag", default="hisim-test:local", help="name of the base image (default: %(default)s)")
    parser.add_argument("--skip-base", action="store_true", help="reuse an existing base image instead of building it")
    parser.add_argument("--skip-check", action="store_true", help="do not run hisim-agent-check after the build")
    parser.add_argument("--no-cache", action="store_true", help="build every layer anew")
    parser.add_argument("--pull", action="store_true", help="pull a newer python base image for the base stage")
    parser.add_argument("--uid", type=int, default=os.getuid(), help="uid of the agent user (default: yours, %(default)s)")
    parser.add_argument("--gid", type=int, default=os.getgid(), help="gid of the agent user (default: yours, %(default)s)")
    parser.add_argument("--smoke", action="store_true", help="the check also builds and imports a PyO3 module (needs crates.io)")
    parser.add_argument("--model", action="store_true", help="the check also queries the model endpoint")
    parser.add_argument("--model-url", help="model endpoint for --model (default: the entrypoint's, host port 8000)")
    parser.add_argument("--dry-run", action="store_true", help="print the commands without running them")
    versions = parser.add_argument_group("version overrides (default: the pins in the Dockerfiles)")
    versions.add_argument("--rust-toolchain")
    versions.add_argument("--node-image", help="e.g. node:22.23.4-bookworm-slim")
    versions.add_argument("--maturin-version")
    versions.add_argument("--nextest-version")
    versions.add_argument("--pi-version")
    versions.add_argument("--hypothesis-version")
    return parser.parse_args()


def main() -> None:
    """Build both images and check the result."""
    arguments = parse_arguments()
    if not arguments.dry_run and shutil.which("docker") is None:
        sys.exit("build_image.py: docker is not on the PATH")
    if not arguments.skip_base:
        build_base(arguments)
    build_agent(arguments)
    if not arguments.skip_check:
        check_image(arguments)
    print(f"\nbuilt {arguments.tag} on {arguments.base_tag} at {git_revision()}")


if __name__ == "__main__":
    main()
