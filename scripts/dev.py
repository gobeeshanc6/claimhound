"""Start the backend (8010), agent service (8090), context server (8020) and dashboard (5174).

    uv run python scripts/dev.py

Ctrl+C stops them all.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = {
    "backend": [
        sys.executable,
        "-m",
        "uvicorn",
        "claimhound.backend.app:app",
        "--port",
        "8010",
        "--reload",
    ],
    "agent": [sys.executable, "-m", "uvicorn", "claimhound.agent.service:app", "--port", "8090"],
    "context": [sys.executable, "-m", "claimhound.context.server", "--port", "8020"],
    "dashboard": ["npm", "run", "dev", "--prefix", "dashboard"],
}


def main() -> None:
    env = {
        **os.environ,
        "CLAIMHOUND_AGENT_URL": os.environ.get("CLAIMHOUND_AGENT_URL", "http://127.0.0.1:8090"),
        "CLAIMHOUND_CONTEXT_URL": os.environ.get(
            "CLAIMHOUND_CONTEXT_URL", "http://127.0.0.1:8020/mcp"
        ),
    }
    processes = [subprocess.Popen(command, cwd=ROOT, env=env) for command in SERVICES.values()]
    print(
        "Backend http://127.0.0.1:8010 · agent service :8090 · context :8020/mcp · "
        "dashboard http://127.0.0.1:5174"
    )
    try:
        for process in processes:
            process.wait()
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
        for process in processes:
            process.wait()


if __name__ == "__main__":
    main()
