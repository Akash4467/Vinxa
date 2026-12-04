"""Build or test the dashboard with the project's own Node, without Next.js telemetry.

Usage: uv run python scripts/dashboard.py {install|build|test|typecheck|e2e}

Node comes from .local/node when present (see README), otherwise from PATH. After `build`, the API
serves the dashboard at http://127.0.0.1:8000/.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "apps" / "dashboard"
LOCAL_NODE = ROOT / ".local" / "node"
COMMANDS = {
    "install": ["npm", "ci", "--no-fund", "--no-audit"],
    "build": ["npm", "run", "build"],
    "test": ["npm", "test"],
    "typecheck": ["npm", "run", "typecheck"],
    # Needs the API and worker running and Microsoft Edge installed.
    "e2e": ["npm", "exec", "--", "playwright", "test"],
}


def main(command: str) -> int:
    env = os.environ | {
        "NEXT_TELEMETRY_DISABLED": "1",
        "npm_config_cache": str(ROOT / ".local" / "npm-cache"),
        "npm_config_update_notifier": "false",
    }
    if LOCAL_NODE.is_dir():
        env["PATH"] = f"{LOCAL_NODE}{os.pathsep}{env.get('PATH', '')}"
    npm = shutil.which("npm", path=env["PATH"])
    if npm is None:
        sys.exit("Node.js is not installed; see README.")
    return subprocess.run(
        [npm, *COMMANDS[command][1:]], cwd=DASHBOARD, env=env, check=False
    ).returncode


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
