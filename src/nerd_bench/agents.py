"""Detection, MCP configuration, and launch plans for coding agents."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

from .config import RunRecord, slugify
from .env import MarketServerInfo
from .models import CLI_MODEL_FLAGS


@dataclass(frozen=True)
class AgentSpec:
    """Definition of a supported coding agent."""

    key: str
    display_name: str
    binaries: tuple[str, ...]
    description: str
    is_gui: bool = False
    macos_apps: tuple[str, ...] = ()


KNOWN_AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec(
        key="claude",
        display_name="Claude Code",
        binaries=("claude",),
        description="Isolated via --strict-mcp-config",
    ),
    AgentSpec(
        key="codex",
        display_name="Codex CLI",
        binaries=("codex",),
        description="Isolated via dedicated CODEX_HOME",
    ),
    AgentSpec(
        key="gemini",
        display_name="Gemini CLI",
        binaries=("gemini",),
        description="Project .gemini/settings.json + --allowed-mcp-server-names",
    ),
    AgentSpec(
        key="agy",
        display_name="Antigravity",
        binaries=("agy",),
        description="Workspace MCP plugin (.agents/plugins/wcapi)",
    ),
    AgentSpec(
        key="opencode",
        display_name="OpenCode",
        binaries=("opencode",),
        description="Project opencode.json local MCP config",
    ),
    AgentSpec(
        key="cursor",
        display_name="Cursor",
        binaries=("cursor",),
        description="Project .cursor/mcp.json",
        is_gui=True,
        macos_apps=("/Applications/Cursor.app",),
    ),
    AgentSpec(
        key="vscode",
        display_name="VS Code",
        binaries=("code",),
        description="Project .vscode/mcp.json",
        is_gui=True,
        macos_apps=("/Applications/Visual Studio Code.app",),
    ),
)

AGENT_SPECS_BY_KEY: dict[str, AgentSpec] = {spec.key: spec for spec in KNOWN_AGENTS}
AGENT_ALIASES: dict[str, str] = {
    "claude-code": "claude",
    "codex-cli": "codex",
    "gemini-cli": "gemini",
    "antigravity": "agy",
    "code": "vscode",
    "vs-code": "vscode",
}


@dataclass(frozen=True)
class DetectedAgent:
    """A known agent found in the user's environment."""

    spec: AgentSpec
    executable: str


@dataclass(frozen=True)
class LaunchPlan:
    """How to start a benchmark session for a versioned run."""

    argv: list[str] | None
    cwd: Path
    env_overrides: dict[str, str]
    is_gui: bool
    fresh_chat_hint: str
    notes: list[str]
    pause_on_exit: bool = True


def resolve_known_spec(name: str) -> AgentSpec | None:
    """Resolve an agent name or alias to a built-in AgentSpec, if any."""
    slug = slugify(name)
    key = AGENT_ALIASES.get(slug, slug)
    return AGENT_SPECS_BY_KEY.get(key)


def _find_agent_executable(spec: AgentSpec) -> str | None:
    for binary in spec.binaries:
        found = shutil.which(binary)
        if found:
            return found
    if sys.platform == "darwin":
        for app_path in spec.macos_apps:
            if Path(app_path).exists():
                return app_path
    return None


def detect_installed_agents() -> list[DetectedAgent]:
    """Scan PATH (and macOS /Applications) for installed coding agents."""
    found: list[DetectedAgent] = []
    for spec in KNOWN_AGENTS:
        exe = _find_agent_executable(spec)
        if exe:
            found.append(DetectedAgent(spec=spec, executable=exe))
    return found


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def configure_agent_environment(
    *,
    kind: str,
    info: MarketServerInfo,
    version: int,
    agent_key: str | None = None,
    display_name: str | None = None,
    model: str | None = None,
    custom_launch_command: str | None = None,
) -> tuple[RunRecord, list[str]]:
    """Configure MCP settings for a versioned agent run and write its manifest."""
    spec = AGENT_SPECS_BY_KEY.get(kind)
    key = agent_key or (spec.key if spec else slugify(display_name or kind))
    label = display_name or (spec.display_name if spec else key)
    extra: dict[str, object] = {}
    notes: list[str] = []

    if kind == "codex":
        codex_home = info.run_dir / "codex-home"
        codex_home.mkdir(parents=True, exist_ok=True)
        extra["codex_home"] = str(codex_home)
        codex_bin = shutil.which("codex")
        if codex_bin:
            env = os.environ.copy()
            env["CODEX_HOME"] = str(codex_home)
            add_res = subprocess.run(
                [
                    codex_bin,
                    "mcp",
                    "add",
                    "wcapi",
                    "--",
                    str(info.python_bin),
                    str(info.server_script),
                ],
                cwd=info.workspace_dir,
                env=env,
                capture_output=True,
                text=True,
            )
            if add_res.returncode != 0:
                detail = (add_res.stderr or add_res.stdout).strip()
                raise RuntimeError(f"codex mcp add failed:\n{detail}")
            notes.append(f"Registered wcapi in isolated CODEX_HOME ({codex_home})")
        else:
            toml_text = (
                "[mcp_servers.wcapi]\n"
                f"command = {json.dumps(str(info.python_bin))}\n"
                f"args = [{json.dumps(str(info.server_script))}]\n"
            )
            (codex_home / "config.toml").write_text(toml_text, encoding="utf-8")
            notes.append(f"Wrote isolated Codex config to {codex_home / 'config.toml'}")

    elif kind == "claude":
        notes.append(f"MCP config saved to {info.mcp_json_path}")
        notes.append("Launches with --strict-mcp-config so your other MCP servers stay off")

    elif kind == "gemini":
        settings_path = info.workspace_dir / ".gemini" / "settings.json"
        _write_json(settings_path, info.mcp_servers_payload)
        extra["project_config"] = str(settings_path)
        notes.append(f"Wrote project MCP settings to {settings_path}")

    elif kind == "agy":
        plugin_dir = info.workspace_dir / ".agents" / "plugins" / "wcapi"
        _write_json(plugin_dir / "plugin.json", {"name": "wcapi"})
        _write_json(plugin_dir / "mcp_config.json", info.mcp_servers_payload)
        extra["plugin_dir"] = str(plugin_dir)
        notes.append(f"Wrote workspace Antigravity MCP plugin to {plugin_dir}")

    elif kind == "opencode":
        oc_path = info.workspace_dir / "opencode.json"
        _write_json(
            oc_path,
            {
                "$schema": "https://opencode.ai/config.json",
                "mcp": {
                    "wcapi": {
                        "type": "local",
                        "command": [str(info.python_bin), str(info.server_script)],
                        "enabled": True,
                    }
                },
            },
        )
        extra["project_config"] = str(oc_path)
        notes.append(f"Wrote OpenCode config to {oc_path}")

    elif kind == "cursor":
        cursor_cfg = info.workspace_dir / ".cursor" / "mcp.json"
        _write_json(cursor_cfg, info.mcp_servers_payload)
        extra["project_config"] = str(cursor_cfg)
        notes.append(f"Wrote Cursor MCP config to {cursor_cfg}")

    elif kind == "vscode":
        vscode_cfg = info.workspace_dir / ".vscode" / "mcp.json"
        _write_json(
            vscode_cfg,
            {
                "servers": {
                    "wcapi": {
                        "type": "stdio",
                        "command": str(info.python_bin),
                        "args": [str(info.server_script)],
                    }
                }
            },
        )
        extra["project_config"] = str(vscode_cfg)
        notes.append(f"Wrote VS Code MCP config to {vscode_cfg}")

    else:
        notes.append(f"Standard mcpServers JSON saved to {info.mcp_json_path}")
        if custom_launch_command:
            notes.append(f"Launch command: {custom_launch_command}")
        else:
            notes.append(f"Open only {info.workspace_dir} in {label} and import {info.mcp_json_path}")

    record = RunRecord(
        version=version,
        run_id=f"{key}-v{version}",
        agent=key,
        display_name=label,
        kind=kind if spec else "generic",
        run_dir=str(info.run_dir),
        workspace_dir=str(info.workspace_dir),
        market_dir=str(info.market_dir),
        mcp_config=str(info.mcp_json_path),
        model_tested=model.strip() if model and model.strip() else None,
        launch_command=custom_launch_command.strip() if custom_launch_command else None,
        extra=extra,
    )
    record.write_manifest()
    return record, notes


def _with_model_flag(argv: list[str] | None, kind: str, model: str | None) -> list[str] | None:
    if argv is None or not model:
        return argv
    flag = CLI_MODEL_FLAGS.get(kind)
    if not flag:
        return argv
    return [*argv, flag, model]


def build_launch_plan(record: RunRecord) -> LaunchPlan:
    """Build the command, cwd, and environment variables to launch a versioned run."""
    cwd = Path(record.workspace_dir)
    env_overrides: dict[str, str] = {}
    notes: list[str] = []

    if record.kind == "claude":
        exe = shutil.which("claude")
        argv = (
            [exe, "--strict-mcp-config", "--mcp-config", record.mcp_config]
            if exe
            else None
        )
        argv = _with_model_flag(argv, "claude", record.model_tested)
        return LaunchPlan(
            argv=argv,
            cwd=cwd,
            env_overrides=env_overrides,
            is_gui=False,
            fresh_chat_hint="Type /clear in Claude Code and press Enter to start a fresh chat.",
            notes=["Claude Code is running with --strict-mcp-config (only the local wcapi server is loaded)."],
        )

    if record.kind == "codex":
        exe = shutil.which("codex")
        codex_home = str(record.extra.get("codex_home") or (Path(record.run_dir) / "codex-home"))
        env_overrides["CODEX_HOME"] = codex_home
        argv = _with_model_flag([exe] if exe else None, "codex", record.model_tested)
        return LaunchPlan(
            argv=argv,
            cwd=cwd,
            env_overrides=env_overrides,
            is_gui=False,
            fresh_chat_hint="Type /new in Codex and press Enter to start a fresh chat.",
            notes=[
                "Sign in if prompted, trust the wcapi folder, and run /mcp to verify 'wcapi' is connected.",
            ],
        )

    if record.kind == "gemini":
        exe = shutil.which("gemini")
        argv = [exe, "--allowed-mcp-server-names", "wcapi"] if exe else None
        argv = _with_model_flag(argv, "gemini", record.model_tested)
        return LaunchPlan(
            argv=argv,
            cwd=cwd,
            env_overrides=env_overrides,
            is_gui=False,
            fresh_chat_hint="Type /clear in Gemini CLI and press Enter to start a fresh chat.",
            notes=["Project .gemini/settings.json is restricted to the local 'wcapi' MCP server."],
        )

    if record.kind == "agy":
        exe = shutil.which("agy")
        argv = _with_model_flag([exe] if exe else None, "agy", record.model_tested)
        return LaunchPlan(
            argv=argv,
            cwd=cwd,
            env_overrides=env_overrides,
            is_gui=False,
            fresh_chat_hint="Start a fresh conversation in Antigravity before sending Prompt 1.",
            notes=["Workspace plugin .agents/plugins/wcapi exposes the local 'wcapi' MCP tools."],
        )

    if record.kind == "opencode":
        exe = shutil.which("opencode")
        argv = _with_model_flag([exe] if exe else None, "opencode", record.model_tested)
        return LaunchPlan(
            argv=argv,
            cwd=cwd,
            env_overrides=env_overrides,
            is_gui=False,
            fresh_chat_hint="Start a fresh session in OpenCode before sending Prompt 1.",
            notes=["Project opencode.json connects the local 'wcapi' MCP server."],
        )

    if record.kind == "cursor":
        exe = shutil.which("cursor")
        argv = [exe, "--new-window", str(cwd)] if exe else None
        if not argv and sys.platform == "darwin" and Path("/Applications/Cursor.app").exists():
            argv = ["open", "-na", "Cursor", "--args", "--new-window", str(cwd)]
        return LaunchPlan(
            argv=argv,
            cwd=cwd,
            env_overrides=env_overrides,
            is_gui=True,
            fresh_chat_hint="Open a new chat tab in Cursor before sending Prompt 1.",
            notes=["Enable the workspace 'wcapi' MCP server in Cursor if prompted."],
        )

    if record.kind == "vscode":
        exe = shutil.which("code")
        argv = [exe, "--new-window", str(cwd)] if exe else None
        if not argv and sys.platform == "darwin" and Path("/Applications/Visual Studio Code.app").exists():
            argv = ["open", "-na", "Visual Studio Code", "--args", "--new-window", str(cwd)]
        return LaunchPlan(
            argv=argv,
            cwd=cwd,
            env_overrides=env_overrides,
            is_gui=True,
            fresh_chat_hint="Open a fresh chat in VS Code before sending Prompt 1.",
            notes=["Start the 'wcapi' server from .vscode/mcp.json if VS Code prompts you."],
        )

    argv = shlex.split(record.launch_command) if record.launch_command else None
    notes.append(f"Open only {record.workspace_dir} as the agent's workspace.")
    notes.append(f"Import MCP config from {record.mcp_config} (stdio transport, server name 'wcapi').")
    return LaunchPlan(
        argv=argv,
        cwd=cwd,
        env_overrides=env_overrides,
        is_gui=False,
        fresh_chat_hint=f"Start a fresh chat in {record.display_name} before sending Prompt 1.",
        notes=notes,
    )
