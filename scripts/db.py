"""Manage the project-local PostgreSQL cluster in .local/pgdata.

Usage: uv run python scripts/db.py {init|start|stop}
"""

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".local" / "pgdata"
LOG = ROOT / ".local" / "postgres.log"
ENV = ROOT / ".env"
PORT = "5434"


def find_binary(name: str) -> str:
    if configured := os.environ.get("VINXA_PG_BIN"):
        return str(Path(configured) / name)
    if found := shutil.which(name):
        return found
    installs = sorted(
        Path("C:/Program Files/PostgreSQL").glob(f"*/bin/{name}.exe"),
        key=lambda path: float(path.parts[-3]),
    )
    if not installs:
        sys.exit(f"{name} not found. Install PostgreSQL 15+ or set VINXA_PG_BIN.")
    return str(installs[-1])


def run(name: str, *args: str, env: dict[str, str] | None = None) -> None:
    # DEVNULL: the server would otherwise inherit our pipes and block the caller.
    subprocess.run(
        [find_binary(name), *args],
        check=True,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def start() -> None:
    options = f"-p {PORT} -c listen_addresses=127.0.0.1"
    run("pg_ctl", "start", "-w", "-D", str(DATA), "-l", str(LOG), "-o", options)


def stop() -> None:
    run("pg_ctl", "stop", "-w", "-m", "fast", "-D", str(DATA))


def init() -> None:
    if DATA.exists():
        sys.exit(f"{DATA} already exists; nothing was changed.")
    if ENV.exists() and "VINXA_DATABASE_URL" in ENV.read_text(encoding="utf-8"):
        sys.exit(".env already sets VINXA_DATABASE_URL; nothing was changed.")
    DATA.parent.mkdir(exist_ok=True)
    password = secrets.token_urlsafe(24)
    with tempfile.TemporaryDirectory(dir=DATA.parent) as folder:
        password_file = Path(folder) / "password"
        password_file.write_text(password, encoding="utf-8")
        run(
            "initdb", "-D", str(DATA), "-U", "vinxa", "--auth=scram-sha-256",
            f"--pwfile={password_file}", "--encoding=UTF8",
            "--locale-provider=builtin", "--builtin-locale=C.UTF-8", "--locale=C",
        )  # fmt: skip
    with ENV.open("a", encoding="utf-8") as env_file:
        url = f"postgresql+asyncpg://vinxa:{password}@127.0.0.1:{PORT}/vinxa"
        env_file.write(f"VINXA_DATABASE_URL={url}\n")
    start()
    environment = os.environ | {"PGPASSWORD": password}
    for database in ("vinxa", "vinxa_test"):
        run("createdb", "-h", "127.0.0.1", "-p", PORT, "-U", "vinxa", database, env=environment)


COMMANDS = {"init": init, "start": start, "stop": stop}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in COMMANDS:
        sys.exit(__doc__)
    try:
        COMMANDS[sys.argv[1]]()
    except subprocess.CalledProcessError as error:
        name = Path(error.cmd[0]).stem
        sys.exit(f"{name} failed with exit code {error.returncode}. See {LOG}.")
