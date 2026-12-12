"""Find where two traces part.

``python -m hisim.component_trace diff-traces A B [--rel-tol X] [--abs-tol X]``
    prints the first call where two traces of one component disagree. Exit 0 when none does, 1 when they part, and 2
    when a trace cannot be read (missing, cut off, not a trace) or holds no calls.
"""

import argparse
import sys
from pathlib import Path

from hisim import log
from hisim.component_trace import trace


def main() -> int:
    """Run the command."""
    parser = argparse.ArgumentParser(prog="python -m hisim.component_trace", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    diff = commands.add_parser("diff-traces", help="the first call where two traces part")
    diff.add_argument("first", type=Path)
    diff.add_argument("second", type=Path)
    diff.add_argument("--rel-tol", type=float, default=0.0, help="relative tolerance; 0 asks for bit-identical")
    diff.add_argument("--abs-tol", type=float, default=0.0)
    arguments = parser.parse_args()
    try:
        divergence = trace.first_divergence(arguments.first, arguments.second, arguments.rel_tol, arguments.abs_tol)
    except trace.TraceReadError as error:
        log.error(str(error))
        return 2
    log.information(divergence or "The traces agree in every call.")
    return 1 if divergence else 0


if __name__ == "__main__":
    sys.exit(main())
