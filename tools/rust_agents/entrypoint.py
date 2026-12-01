#!/usr/bin/env python3
"""Prepare a HiSim Rust-agent container for its user, then run the given command.

It writes Pi's model configuration from the environment, so one image serves every
OpenAI-compatible endpoint, gives the container its own Cargo home and HiSim cache, and puts the
mounted worktree on the Python path. The environment it reads, with its defaults:

``HISIM_AGENT_MODEL_URL``        ``http://host.docker.internal:8000/v1``
``HISIM_AGENT_MODEL_ID``         ``deepseek-v4.1-flash``
``HISIM_AGENT_API_KEY``          ``local`` (a vLLM server without ``--api-key`` ignores it)
``HISIM_AGENT_CONTEXT_WINDOW``   ``524288`` tokens
``HISIM_AGENT_MAX_TOKENS``       ``32768`` tokens per reply
``HISIM_AGENT_THINKING``         ``high`` (Pi's default thinking level)
"""

import json
import os
import sys
from pathlib import Path

WORKSPACE = Path("/workspace")
PROVIDER = "local"


def write_pi_configuration(home: Path) -> None:
    """Write ``models.json`` and ``settings.json`` into Pi's agent directory."""
    agent_dir = Path(os.environ.get("PI_CODING_AGENT_DIR", home / ".pi" / "agent"))
    agent_dir.mkdir(parents=True, exist_ok=True)
    model_id = os.environ.get("HISIM_AGENT_MODEL_ID", "deepseek-v4.1-flash")
    models = {
        "providers": {
            PROVIDER: {
                "baseUrl": os.environ.get("HISIM_AGENT_MODEL_URL", "http://host.docker.internal:8000/v1"),
                "api": "openai-completions",
                "apiKey": os.environ.get("HISIM_AGENT_API_KEY", "local"),
                "models": [
                    {
                        "id": model_id,
                        "reasoning": True,
                        "contextWindow": int(os.environ.get("HISIM_AGENT_CONTEXT_WINDOW", "524288")),
                        "maxTokens": int(os.environ.get("HISIM_AGENT_MAX_TOKENS", "32768")),
                        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                    }
                ],
            }
        }
    }
    settings = {
        "defaultProvider": PROVIDER,
        "defaultModel": model_id,
        "defaultThinkingLevel": os.environ.get("HISIM_AGENT_THINKING", "high"),
        "enableInstallTelemetry": False,
        "quietStartup": True,
        # Pi's default of 5 min kills a request while the local server composes a long tool call, which it streams
        # only once complete: every retry of a large edit then dies the same way and the session ends.
        "httpIdleTimeoutMs": int(os.environ.get("HISIM_AGENT_HTTP_IDLE_TIMEOUT_MS", str(30 * 60 * 1000))),
    }
    (agent_dir / "models.json").write_text(json.dumps(models, indent=2) + "\n", encoding="utf-8")
    (agent_dir / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    """Set up the environment and replace this process with the command."""
    home = Path.home()
    os.environ.setdefault("CARGO_HOME", str(home / ".cargo"))
    # The one cache variable HiSim reads; HISIM_CACHE_DIR is retired and fails a run that sets it.
    os.environ.setdefault("HISIM_CACHE_DIRECTORIES", str(home / "hisim-cache"))
    Path(os.environ["CARGO_HOME"]).mkdir(parents=True, exist_ok=True)
    for directory in os.environ["HISIM_CACHE_DIRECTORIES"].split(os.pathsep):
        Path(directory).mkdir(parents=True, exist_ok=True)
    if (WORKSPACE / "hisim").is_dir():
        paths = [str(WORKSPACE)] + [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
        os.environ["PYTHONPATH"] = os.pathsep.join(paths)
    write_pi_configuration(home)
    command = sys.argv[1:] or ["bash"]
    os.execvp(command[0], command)


if __name__ == "__main__":
    main()
