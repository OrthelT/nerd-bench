"""Read only benchmark turns from workspace-specific agent logs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import re

from .config import RunRecord
from .ui import ORIGINAL_ANALYSIS, ORIGINAL_WEBSITE, PROMPT_1, PROMPT_2


@dataclass
class Recording:
    analysis: str = ""
    tools: list[dict] = field(default_factory=list)
    delivery: str = ""
    artifact: Path | None = None


def tool_evidence(item: dict) -> dict:
    """Keep names, parameters and success, excluding unrelated terminal and tool output."""
    args = item.get("arguments") or {}
    return {
        "tool": item["tool"],
        "arguments": {
            k: v
            for k, v in args.items()
            if k
            in {
                "type_id",
                "fit_id",
                "doctrine_id",
                "days",
                "limit",
                "offset",
                "recent_days",
                "baseline_days",
                "min_recent_volume",
                "direction",
            }
        },
        "success": item.get("status") == "completed" and not item.get("error"),
    }


def _read_session(path: Path, run: RunRecord) -> Recording | None:
    record = Recording()
    phase = ""
    calls = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            event = json.loads(line)
            if run.kind == "codex":
                payload = event["payload"]
                item = payload.get("item", {})
                if payload.get("type") == "item_completed" and item.get("type") == "UserMessage":
                    user = "".join(c.get("text", "") for c in item["content"])
                elif payload.get("type") == "message" and payload.get("role") == "user":
                    user = "".join(c.get("text", "") for c in payload["content"])
                    if user.startswith("<environment_context>"):
                        continue
                else:
                    user = None
                if event["type"] == "session_meta" and payload.get("cwd") != run.workspace_dir:
                    return None
                if (
                    phase == "analysis"
                    and item.get("type") == "McpToolCall"
                    and item.get("server") == "wcapi"
                ):
                    record.tools.append(tool_evidence(item))
                if phase and payload.get("type") == "task_complete":
                    setattr(record, phase, payload.get("last_agent_message") or "")
            else:
                if event.get("isMeta") or event.get("isSidechain") or event.get("cwd") != run.workspace_dir:
                    continue
                message = event.get("message") or {}
                content = message.get("content")
                user = content if event["type"] == "user" and isinstance(content, str) else None
                if phase and isinstance(content, list):
                    for block in content:
                        name = block.get("name", "")
                        if phase == "analysis" and name.startswith("mcp__wcapi__"):
                            calls[block["id"]] = dict(tool=name.split("__")[-1], arguments=block["input"])
                        if block.get("tool_use_id") in calls:
                            call = calls.pop(block["tool_use_id"])
                            call["status"] = "failed" if block.get("is_error") else "completed"
                            record.tools.append(tool_evidence(call))
                        if phase == "delivery" and name == "Artifact" and block["input"].get("file_path"):
                            record.artifact = Path(block["input"]["file_path"])
                    if event["type"] == "assistant" and message.get("stop_reason") == "end_turn":
                        setattr(record, phase, "\n".join(b["text"] for b in content if b["type"] == "text"))
            if user is not None:
                if user.strip() in (ORIGINAL_ANALYSIS, PROMPT_1) and not record.analysis:
                    if datetime.fromisoformat(event["timestamp"]) < datetime.fromisoformat(run.created_at):
                        return None
                    phase = "analysis"
                elif user.strip() in (ORIGINAL_WEBSITE, PROMPT_2) and record.analysis:
                    phase = "delivery"
                elif phase:
                    break
            if record.delivery:
                break
    return record if record.analysis.strip() else None


def session_paths(run: RunRecord):
    if run.kind == "codex":
        home = Path(run.extra.get("codex_home") or Path(run.run_dir) / "codex-home")
        return (home / "sessions").rglob("*.jsonl")
    elif run.kind == "claude":
        home = Path(os.getenv("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
        key = re.sub("[^a-zA-Z0-9]", "-", run.workspace_dir)
        return (home / "projects" / key).glob("*.jsonl")
    return ()


def find_recording(run: RunRecord) -> Recording | None:
    matches = []
    for path in session_paths(run):
        try:
            record = _read_session(path, run)
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            continue  # Old, partial, or unsupported log. Keep manual capture available.
        if record:
            matches.append(record)
    return matches[0] if len(matches) == 1 else None
