"""The entry point of ``python -m scripts.pr_stack``."""

from __future__ import annotations

import argparse
import sys
from typing import Optional, Sequence

from scripts.pr_stack import check, ci_slots, findings, follow, next_up, panel
from scripts.pr_stack_roller import DEFAULT_REPO


def build_parser() -> argparse.ArgumentParser:
    """Build the command line of every command; each sets ``run`` to the function that carries it out."""
    parser = argparse.ArgumentParser(prog="python -m scripts.pr_stack", description="The rules for a stack of pull requests, as commands.")
    parser.add_argument("--repo", default=DEFAULT_REPO, help=f"GitHub owner/repo (default: {DEFAULT_REPO}).")
    commands = parser.add_subparsers(dest="command", required=True)
    check.add_command(commands)
    ci_slots.add_command(commands)
    findings.add_command(commands)
    follow.add_command(commands)
    next_up.add_command(commands)
    panel.add_command(commands)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run one command and return its exit code."""
    args = build_parser().parse_args(argv)
    exit_code: int = args.run(args)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
