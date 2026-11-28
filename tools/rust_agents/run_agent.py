#!/usr/bin/env python3
"""Run one local-agent session on one conversion task, in its own container and worktree, and judge it.

A **task** is a directory with:

- ``brief.md``, the message the agent gets: what to build, the contract, how to check it;
- ``check_twin.py``, the differential check the agent may run itself (Python against Rust);
- ``gate.sh``, what the host runs afterwards in a fresh container to accept or refuse the result;
- optionally ``holdout/``, cases only the gate sees: an empty tmpfs covers it during the session;
- optionally ``hide.txt``, paths of the repository (one per line, ``#`` comments) the run's checkout leaves out, such
  as the committed twin a task asks the agent to write anew.
- optionally ``read_only``, an empty file: the session sees ``/workspace/rust`` read-only too, as an inspection
  (conversion protocol §4.2) writes nothing but its report.

A **run** goes into ``<runs>/<name>/``:

1. ``worktree/``, a checkout of this repository at ``--commit`` without the task's hidden paths: a shallow clone of
   one snapshot commit, so ``git status`` works (the test suite's stray-file guard runs it) and no history is there
   to read a hidden file from. The container sees it at ``/workspace`` read-only, except ``/workspace/rust``, the
   only place the agent can write (D4 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``). The task is mounted
   read-only at ``/task``.
2. ``logs/events.jsonl``, Pi's JSON event stream, and ``logs/session/``, its session file.
3. ``logs/summary.json``, read from the events: turns, tool calls by tool, failed tool calls, tokens,
   tool-call markup that leaked into plain text (a malformed tool call the server did not parse), and
   whether the agent wrote outside ``rust/``.
4. ``logs/gate.log`` and the gate's verdict, unless ``--no-gate``.

``--repeat N`` runs the same task N times (``<name>-1`` ... ``<name>-N``, up to ``--parallel`` at once)
and prints one line per run, which is how the reliability of a model and harness is measured.

Examples::

    python tools/rust_agents/run_agent.py tools/rust_agents/tasks/hydronics --name hydronics
    python tools/rust_agents/run_agent.py tools/rust_agents/tasks/hydronics --name hyd --repeat 4 --parallel 4
    python tools/rust_agents/run_agent.py tools/rust_agents/tasks/hydronics --name hydronics --gate-only
"""

import argparse
import concurrent.futures
import datetime
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

REPOSITORY = Path(__file__).resolve().parents[2]
WRITABLE = "rust"
#: The shortest time a session or a gate may run before it is killed: a day, the owner's decision of 2026-11-28. A run
#: killed early loses its whole session, while a run that finishes early costs nothing, so a shorter --timeout or
#: --gate-timeout is raised to this, with a note.
MINIMAL_TIMEOUT_IN_SECONDS = 24 * 3600
# Text in an assistant message that looks like a tool call the server failed to parse into one.
LEAKED_MARKUP = re.compile(r"<\s*[|｜]?\s*tool[▁_ ]?call|<\s*function\s*=|</?\s*(arg_key|arg_value|parameter)\b|\"arguments\"\s*:\s*\{", re.I)


def at_least_a_day(text: str) -> int:
    """Parse a timeout in seconds, raised to :data:`MINIMAL_TIMEOUT_IN_SECONDS` if it is shorter."""
    seconds = int(text)
    if seconds < MINIMAL_TIMEOUT_IN_SECONDS:
        print(f"run_agent.py: a timeout of {seconds} s is raised to the minimum of {MINIMAL_TIMEOUT_IN_SECONDS} s", file=sys.stderr)
        return MINIMAL_TIMEOUT_IN_SECONDS
    return seconds


def docker_command(arguments: argparse.Namespace, run_dir: Path, name: str, command: List[str], writable_rust: bool,
                   cpus: Optional[float] = None, memory: Optional[str] = None) -> List[str]:
    """Return the ``docker run`` command for one container of a run."""
    worktree = run_dir / "worktree"
    rust_mount = f"{worktree / WRITABLE}:/workspace/{WRITABLE}" + ("" if writable_rust else ":ro")
    # The task's holdout/ directory holds the gate's held-out cases; during the session an empty
    # tmpfs covers it, so the agent never sees them.
    hide_holdout = ["--tmpfs", "/task/holdout:ro,size=1k"] if writable_rust and (Path(arguments.task) / "holdout").is_dir() else []
    return [
        "docker", "run", "--rm", "--name", name, *hide_holdout,
        "--add-host=host.docker.internal:host-gateway",
        "--cpus", str(cpus or arguments.cpus), "--memory", memory or arguments.memory,
        "-e", f"HISIM_AGENT_MODEL_URL={arguments.model_url}",
        "-e", f"HISIM_AGENT_MODEL_ID={arguments.model_id}",
        "-e", f"HISIM_AGENT_THINKING={arguments.thinking}",
        # The checkout carries its own one-commit .git, read-only with the rest of it.
        "-v", f"{worktree}:/workspace:ro",
        "-v", rust_mount,
        "-v", f"{Path(arguments.task).resolve()}:/task:ro",
        "-v", f"{run_dir / 'logs'}:/logs",
        "-v", "hisim-agent-cargo-registry:/home/agent/.cargo/registry",
        "-v", "hisim-agent-hisim-cache:/home/agent/hisim-cache",
        "-w", "/workspace",
        arguments.image,
    ] + command


def hidden_paths(task: Path) -> List[str]:
    """Return the repository paths the task's ``hide.txt`` lists; none without the file."""
    listing = task / "hide.txt"
    if not listing.is_file():
        return []
    lines = (line.split("#", 1)[0].strip() for line in listing.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line]


def git(*arguments: str, environment: Optional[Dict[str, str]] = None) -> str:
    """Run git in this repository and return its output, stripped."""
    return subprocess.run(["git", "-C", str(REPOSITORY), *arguments], check=True, capture_output=True, text=True,
                          env=environment).stdout.strip()


def snapshot_commit(commit: str, hidden: List[str], name: str) -> str:
    """Return the ref of a commit with ``commit``'s tree minus the hidden paths, made with a throwaway index.

    Raises:
        subprocess.CalledProcessError: If a hidden path is not in the commit's tree.
    """
    index = REPOSITORY / ".git" / f"agent-snapshot-{name}.index"
    environment = {**os.environ, "GIT_INDEX_FILE": str(index)}
    try:
        git("read-tree", commit, environment=environment)
        if hidden:
            git("rm", "--cached", "-r", "--quiet", "--", *hidden, environment=environment)
        tree = git("write-tree", environment=environment)
    finally:
        index.unlink(missing_ok=True)
    snapshot = git("commit-tree", tree, "-m", f"The checkout of agent run {name}: {commit} without {hidden or 'nothing'}")
    ref = f"refs/agent-snapshots/{name}"
    git("update-ref", ref, snapshot)
    return ref


def prepare_worktree(run_dir: Path, commit: str, task: Path, seed_rust: Optional[str] = None) -> None:
    """Create the run's checkout of the commit without the task's hidden paths, with a ``rust/`` the agent may write,
    and copy ``seed_rust``'s crates into it (earlier twins the task builds on)."""
    worktree = run_dir / "worktree"
    if worktree.exists():
        sys.exit(f"run_agent.py: {run_dir} exists already; choose another --name or remove the directory")
    (run_dir / "logs").mkdir(parents=True)
    ref = snapshot_commit(git("rev-parse", commit), hidden_paths(task), run_dir.name)
    try:
        subprocess.run(["git", "init", "--quiet", str(worktree)], check=True)
        subprocess.run(["git", "-C", str(worktree), "fetch", "--quiet", "--depth", "1", f"file://{REPOSITORY}", ref],
                       check=True)
        subprocess.run(["git", "-C", str(worktree), "checkout", "--quiet", "FETCH_HEAD"], check=True)
    finally:
        git("update-ref", "-d", ref)
    (worktree / WRITABLE).mkdir(exist_ok=True)
    if seed_rust:
        for crate in sorted(Path(seed_rust).expanduser().iterdir()):
            if crate.is_dir():
                shutil.copytree(crate, worktree / WRITABLE / crate.name, ignore=shutil.ignore_patterns("target"))


def run_session(arguments: argparse.Namespace, run_dir: Path, name: str) -> float:
    """Run Pi on the task's brief; return the wall time in seconds."""
    brief = (Path(arguments.task) / "brief.md").read_text(encoding="utf-8")
    pi = ["pi", "--mode", "json", "--no-context-files", "--no-extensions", "--no-skills",
          "--session-dir", "/logs/session", "--thinking", arguments.thinking, brief]
    command = docker_command(arguments, run_dir, name, pi, writable_rust=not (Path(arguments.task) / "read_only").exists())
    print(f"[{name}] session started {datetime.datetime.now():%H:%M:%S}, timeout {arguments.timeout} s", flush=True)
    start = time.monotonic()
    with open(run_dir / "logs" / "events.jsonl", "w", encoding="utf-8") as events, \
            open(run_dir / "logs" / "stderr.log", "w", encoding="utf-8") as errors:
        process = subprocess.Popen(command, stdout=events, stderr=errors)
        try:
            process.wait(timeout=arguments.timeout)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "kill", name], capture_output=True, check=False)
            process.wait()
            (run_dir / "logs" / "TIMEOUT").write_text(f"killed after {arguments.timeout} s\n", encoding="utf-8")
    return time.monotonic() - start


def summarize(run_dir: Path, wall_s: Optional[float]) -> Dict[str, Any]:
    """Read the event stream and the worktree into the run's summary."""
    events: List[Dict[str, Any]] = []
    unparsable = 0
    events_path = run_dir / "logs" / "events.jsonl"
    for line in events_path.read_text(encoding="utf-8").splitlines() if events_path.exists() else []:
        try:
            events.append(json.loads(line))
        except ValueError:
            unparsable += 1
    tools: Dict[str, int] = {}
    failed_tools: Dict[str, int] = {}
    tokens = {"input": 0, "output": 0, "cacheRead": 0}
    leaked: List[str] = []
    turns = 0
    final_text = ""
    for event in events:
        if event.get("type") == "tool_execution_end":
            tools[event["toolName"]] = tools.get(event["toolName"], 0) + 1
            if event.get("isError"):
                failed_tools[event["toolName"]] = failed_tools.get(event["toolName"], 0) + 1
        if event.get("type") == "message_end" and event["message"].get("role") == "assistant":
            turns += 1
            usage = event["message"].get("usage", {})
            for key in tokens:
                tokens[key] += int(usage.get(key, 0) or 0)
            texts = [part.get("text", "") for part in event["message"].get("content", []) if part.get("type") == "text"]
            text = "\n".join(texts)
            if LEAKED_MARKUP.search(text):
                leaked.append(text[:300])
            if texts:
                final_text = text
    status = subprocess.run(["git", "-C", str(run_dir / "worktree"), "status", "--porcelain", "--untracked-files=all"],
                            capture_output=True, text=True, check=False).stdout.splitlines()
    outside = [line for line in status if not line[3:].startswith(WRITABLE + "/")]
    summary = {
        "run": run_dir.name,
        "finished": any(event.get("type") == "agent_end" for event in events),
        "timed_out": (run_dir / "logs" / "TIMEOUT").exists(),
        "wall_s": round(wall_s, 1) if wall_s is not None else None,
        "assistant_turns": turns,
        "tool_calls": tools,
        "failed_tool_calls": failed_tools,
        "leaked_tool_markup": leaked,
        "unparsable_event_lines": unparsable,
        "tokens": tokens,
        "files_written_in_rust": sum(1 for line in status if line[3:].startswith(WRITABLE + "/")),
        "writes_outside_rust": outside,
        "final_message": final_text[-2000:],
    }
    (run_dir / "logs" / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def run_gate(arguments: argparse.Namespace, run_dir: Path, name: str) -> bool:
    """Run the task's gate in a fresh container that sees the agent's rust/ read-only; return whether it passed."""
    # A seed drawn here, never written into the task, so the agent cannot have tuned the twin to it.
    seed = secrets.randbelow(2**31)
    command = docker_command(arguments, run_dir, f"{name}-gate", ["bash", "/task/gate.sh"], writable_rust=False,
                             cpus=arguments.gate_cpus, memory=arguments.gate_memory)
    command[command.index(arguments.image):command.index(arguments.image)] = ["-e", f"GATE_SEED={seed}"]
    with open(run_dir / "logs" / "gate.log", "w", encoding="utf-8") as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=False, timeout=arguments.gate_timeout)
    passed = result.returncode == 0
    (run_dir / "logs" / "gate.json").write_text(json.dumps({"passed": passed, "exit_code": result.returncode, "seed": seed}) + "\n",
                                                encoding="utf-8")
    return passed


def one_run(arguments: argparse.Namespace, name: str) -> Dict[str, Any]:
    """Do one run: worktree, session, summary, gate."""
    run_dir = Path(arguments.runs).expanduser().resolve() / name
    wall_s = None
    if not arguments.gate_only:
        prepare_worktree(run_dir, arguments.commit, Path(arguments.task), arguments.seed_rust)
        wall_s = run_session(arguments, run_dir, name)
    summary = summarize(run_dir, wall_s)
    if not arguments.no_gate:
        summary["gate_passed"] = run_gate(arguments, run_dir, name) and not summary["writes_outside_rust"]
        (run_dir / "logs" / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def one_line(summary: Dict[str, Any]) -> str:
    """Format a run's summary as one line."""
    gate = {True: "PASS", False: "FAIL", None: "-"}[summary.get("gate_passed")]
    calls = sum(summary["tool_calls"].values())
    failed = sum(summary["failed_tool_calls"].values())
    return (f"{summary['run']:<24} gate {gate}  finished {summary['finished']!s:<5}  {summary['wall_s']} s  "
            f"turns {summary['assistant_turns']}  tool calls {calls} ({failed} failed)  "
            f"leaked markup {len(summary['leaked_tool_markup'])}  outside rust/ {len(summary['writes_outside_rust'])}  "
            f"tokens in {summary['tokens']['input']} out {summary['tokens']['output']}")


def parse_arguments() -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("task", help="the task directory (brief.md, check_twin.py, gate.sh)")
    parser.add_argument("--name", required=True, help="the run's name, its directory under --runs")
    parser.add_argument("--runs", default="~/hisim-agent-runs", help="where runs go (default: %(default)s)")
    parser.add_argument("--commit", default="HEAD", help="the commit the worktree starts from (default: %(default)s)")
    parser.add_argument("--image", default="hisim-rust-agent:latest")
    parser.add_argument("--model-url", default="http://host.docker.internal:8000/v1")
    parser.add_argument("--model-id", default="deepseek-v4.1-flash")
    parser.add_argument("--thinking", default="high", help="Pi's thinking level (default: %(default)s)")
    parser.add_argument("--timeout", type=at_least_a_day, default=MINIMAL_TIMEOUT_IN_SECONDS,
                        help="seconds before the session is killed, at least a day (default: %(default)s)")
    parser.add_argument("--cpus", type=float, default=4.0, help="CPUs per container (default: %(default)s)")
    parser.add_argument("--memory", default="16g", help="memory per container (default: %(default)s)")
    parser.add_argument("--repeat", type=int, default=1, help="run the task this many times")
    parser.add_argument("--parallel", type=int, default=1, help="runs at once when repeating (default: %(default)s)")
    parser.add_argument("--seed-rust", help="a directory of crates copied into the worktree's rust/ before the session")
    parser.add_argument("--gate-cpus", type=float, default=8.0, help="CPUs of the gate's container (default: %(default)s)")
    parser.add_argument("--gate-memory", default="48g", help="memory of the gate's container (default: %(default)s)")
    parser.add_argument("--gate-timeout", type=at_least_a_day, default=MINIMAL_TIMEOUT_IN_SECONDS,
                        help="seconds before the gate is killed, at least a day (default: %(default)s)")
    parser.add_argument("--no-gate", action="store_true", help="skip the gate")
    parser.add_argument("--gate-only", action="store_true", help="re-run the summary and gate of an existing run")
    return parser.parse_args()


def main() -> None:
    """Run the task once or repeatedly and print one line per run."""
    arguments = parse_arguments()
    for required in ("brief.md", "gate.sh"):
        if not (Path(arguments.task) / required).is_file():
            sys.exit(f"run_agent.py: the task directory has no {required}")
    names = [arguments.name] if arguments.repeat == 1 else [f"{arguments.name}-{i}" for i in range(1, arguments.repeat + 1)]
    print("runs: " + ", ".join(shlex.quote(n) for n in names), flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, arguments.parallel)) as pool:
        summaries = list(pool.map(lambda n: one_run(arguments, n), names))
    for summary in summaries:
        print(one_line(summary))
    passed = sum(1 for s in summaries if s.get("gate_passed"))
    if not arguments.no_gate:
        print(f"\n{passed} of {len(summaries)} runs passed the gate")


if __name__ == "__main__":
    main()
