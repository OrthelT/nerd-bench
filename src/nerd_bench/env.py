"""Clean workspace creation and local MCP server verification."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile

INPUTS = {
    "wcapi.zip": "89e58d897133534ad5c8d3bc3f8b868822b0bfc200b74d98384412d109348e51",
    "market.db.gz": "a12bfcd89fd1f4e15cea4897bb5b7ccd757023f5180cafe642ab7b032a18f8f0",
}

REQUIRED_FILES = ("prepare.py", "verify.py", "local_market.py", "wcapi.zip", "market.db.gz")


@dataclass(frozen=True)
class MarketServerInfo:
    """Paths created for a single isolated benchmark run."""

    run_dir: Path
    market_dir: Path
    workspace_dir: Path
    python_bin: Path
    server_script: Path
    mcp_json_path: Path

    @property
    def mcp_server_entry(self) -> dict[str, object]:
        return {
            "command": str(self.python_bin),
            "args": [str(self.server_script)],
        }

    @property
    def mcp_servers_payload(self) -> dict[str, object]:
        return {"mcpServers": {"wcapi": self.mcp_server_entry}}


def find_repo_root() -> Path:
    """Locate the nerd-bench repository root containing the frozen market assets."""
    candidates = [
        Path(__file__).resolve().parents[2],
        Path.cwd(),
    ]
    for candidate in candidates:
        if all((candidate / name).is_file() for name in REQUIRED_FILES):
            return candidate.resolve()
    raise RuntimeError(
        "Could not locate nerd-bench assets (wcapi.zip, market.db.gz, local_market.py). "
        "Run this command from inside the nerd-bench repository."
    )


def validate_runs_dir(runs_dir: Path, repo_root: Path) -> Path:
    """Ensure the chosen eval runs directory is outside the nerd-bench repo."""
    resolved = runs_dir.expanduser().resolve()
    if resolved == repo_root or repo_root in resolved.parents:
        raise ValueError(
            f"Eval runs folder must be outside the nerd-bench repository ({repo_root})."
        )
    return resolved


def prepare_run(dest: Path, repo_root: Path | None = None) -> MarketServerInfo:
    """Create an isolated local wcapi market server and clean agent workspace."""
    root = repo_root or find_repo_root()
    dest = dest.expanduser().resolve()
    if dest == root or root in dest.parents or dest.exists():
        raise ValueError(f"Choose a new directory outside {root}: {dest}")
    if not shutil.which("uv"):
        raise RuntimeError("uv is required to set up the local wcapi market server.")

    for name, expected in INPUTS.items():
        path = root / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise RuntimeError(f"Missing or modified {name}. Restore it from the repository.")

    server = dest / "market"
    try:
        with ZipFile(root / "wcapi.zip") as archive:
            server.mkdir(parents=True)
            for filename in ("wcapi.zip", "market.db.gz", "local_market.py"):
                shutil.copyfile(root / filename, server / filename)
            for filename in ("pyproject.toml", "uv.lock", ".python-version"):
                (server / filename).write_bytes(archive.read("wcapi/" + filename))

            env = os.environ.copy()
            for key in ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "UV_WORKSPACE"):
                env.pop(key, None)

            sync_cmd = ["uv", "sync", "--locked", "--no-dev", "--no-install-project"]
            result = subprocess.run(
                sync_cmd,
                cwd=server,
                env=env,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                offline = subprocess.run(
                    [*sync_cmd, "--offline"],
                    cwd=server,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                if offline.returncode != 0:
                    detail = (result.stderr or result.stdout or offline.stderr).strip()
                    raise RuntimeError(f"uv sync failed while preparing {dest}:\n{detail}")

            archive.extractall(dest)
    except Exception:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        raise

    python_bin = server / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    server_script = server / "local_market.py"
    mcp_json_path = server / "wcapi.json"

    info = MarketServerInfo(
        run_dir=dest,
        market_dir=server,
        workspace_dir=dest / "wcapi",
        python_bin=python_bin,
        server_script=server_script,
        mcp_json_path=mcp_json_path,
    )
    mcp_json_path.write_text(
        json.dumps(info.mcp_servers_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    return info


def verify_run(info: MarketServerInfo, repo_root: Path | None = None) -> str:
    """Verify the local MCP server responds with all 16 tools and snapshot checks."""
    root = repo_root or find_repo_root()
    verify_script = root / "verify.py"
    result = subprocess.run(
        [str(info.python_bin), str(verify_script)],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"MCP verification failed:\n{detail}")
    return result.stdout.strip()
