"""Prepare a clean workspace and optionally a local wcapi replay for the operator."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
INPUTS = {
    "wcapi.zip": "89e58d897133534ad5c8d3bc3f8b868822b0bfc200b74d98384412d109348e51",
    "market.db.gz": "a12bfcd89fd1f4e15cea4897bb5b7ccd757023f5180cafe642ab7b032a18f8f0",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="A new directory outside this repository")
    parser.add_argument("--live", action="store_true", help="Only extract the participant workspace")
    args = parser.parse_args()
    dest = args.directory.resolve()
    if dest == ROOT or ROOT in dest.parents or dest.exists():
        parser.error("Choose a new directory outside this repository.")
    if not args.live and not shutil.which("uv"):
        parser.error("Install uv first, or use --live with an existing wcapi MCP connection.")
    for name, expected in INPUTS.items():
        if name == "market.db.gz" and args.live:
            continue
        path = ROOT / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            parser.error(f"Missing or changed {name}. Restore it from the original release.")

    # Keep the runtime separate so dependency installation cannot modify the workspace.
    with ZipFile(ROOT / "wcapi.zip") as archive:
        if not args.live:
            server = dest / "market"
            server.mkdir(parents=True)
            for filename in ("wcapi.zip", "market.db.gz", "local_market.py"):
                shutil.copyfile(ROOT / filename, server / filename)
            for filename in ("pyproject.toml", "uv.lock", ".python-version"):
                (server / filename).write_bytes(archive.read("wcapi/" + filename))
            env = os.environ.copy()
            for key in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_WORKSPACE"):
                env.pop(key, None)
            subprocess.run(
                ["uv", "sync", "--locked", "--no-dev", "--no-install-project"],
                cwd=server, env=env, check=True,
            )
            python = server / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            config = {"command": str(python), "args": [str(server / "local_market.py")]}
            print(json.dumps({"mcpServers": {"wcapi": config}}, indent=2))
        archive.extractall(dest)
    print(f"Open only {dest / 'wcapi'} in a fresh session.", file=sys.stderr)


if __name__ == "__main__":
    main()
