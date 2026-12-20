"""Headless benchmark adapters. Only structured, completed turns count."""

from __future__ import annotations

import json
import os
import subprocess

from .agents import build_launch_plan
from .config import RunRecord, SNAPSHOT_DATE
from .recordings import tool_evidence


class Blocked(RuntimeError):
    pass


def _freshness(result: dict) -> dict:
    for block in result.get("content", []):
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        try:
            rows = json.loads(block["text"])["tables"]
            stamps = {row["table"]: row["updated_at"] for row in rows}
            if len(rows) == len(stamps) == 5 and all(
                isinstance(k, str) and k and isinstance(v, str) and v.startswith(SNAPSHOT_DATE)
                for k, v in stamps.items()
            ):
                return stamps
        except (KeyError, TypeError, ValueError):
            continue
    return {}


def _codex(events):
    thread = reply = None
    calls = []
    completed = False
    for event in events:
        kind = event["type"]
        if kind == "thread.started":
            thread = event["thread_id"]
        elif kind == "item.completed":
            item = event["item"]
            if item["type"] == "agent_message" and item.get("phase") in (None, "final_answer"):
                reply = item["text"]
            elif item["type"] == "mcp_tool_call" and item["server"] == "wcapi":
                calls.append(item)
        elif kind == "turn.completed":
            completed = True
            break
        elif kind == "turn.failed":
            break
    if not completed:
        raise RuntimeError("No completed Codex turn.")
    return thread, reply, calls


def _claude(events):
    pending = {}
    calls = []
    for event in events:
        if event["type"] == "result":
            if event.get("subtype") != "success" or event.get("is_error"):
                break
            return event["session_id"], event.get("result"), calls
        if event["type"] not in ("user", "assistant"):
            continue
        for block in event["message"]["content"]:
            if not isinstance(block, dict):
                continue
            if block.get("name", "").startswith("mcp__wcapi__"):
                pending[block["id"]] = dict(tool=block["name"].split("__")[-1], arguments=block["input"])
            if block.get("tool_use_id") in pending:
                call = pending.pop(block["tool_use_id"])
                content = block["content"]
                if isinstance(content, str):
                    content = [{"type": "text", "text": content}]
                call.update(
                    status="failed" if block.get("is_error") else "completed", result={"content": content}
                )
                calls.append(call)
    raise RuntimeError("No successful Claude result.")


def run_turn(run: RunRecord, prompt: str, resume: str | None = None) -> dict:
    plan = build_launch_plan(run)
    if not plan.argv:
        raise RuntimeError(f"Install {run.kind} first.")
    if run.kind == "codex":
        cmd = [
            plan.argv[0],
            "exec",
            "--json",
            "--skip-git-repo-check",
            "-s",
            "workspace-write",
            "-c",
            "mcp_servers.wcapi.required=true",
            *plan.argv[1:],
        ]
        if resume:
            cmd.extend(["resume", resume])
        cmd.append("-")
        parse = _codex
    elif run.kind == "claude":
        cmd = [
            *plan.argv,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            "mcp__wcapi",
            "Edit(./analysis.md)",
            "Edit(./website.html)",
            "Write(./analysis.md)",
            "Write(./website.html)",
        ]
        if resume:
            cmd.extend(["--resume", resume])
        parse = _claude
    else:
        raise ValueError("Use manual scoring for this agent.")
    env = {**os.environ, **plan.env_overrides}
    env.pop("NERD_BENCH_EVALUATOR_CMD", None)
    proc = subprocess.run(
        cmd, input=prompt, cwd=plan.cwd, env=env, text=True, capture_output=True, timeout=1800
    )
    if proc.returncode:
        if (
            "required mcp" in proc.stderr.lower()
            or "wcapi" in proc.stderr.lower()
            and "failed" in proc.stderr.lower()
        ):
            raise Blocked("wcapi failed to start. Verify the isolated MCP setup.")
        raise RuntimeError(
            f"{run.kind} exited {proc.returncode}. Check isolated login and MCP configuration."
        )
    thread, reply, calls = parse(json.loads(line) for line in proc.stdout.splitlines() if line.strip())
    if not thread or not reply or not reply.strip() or (resume and thread != resume):
        raise RuntimeError("Missing final reply or wrong conversation.")
    tools = []
    stamps = {}
    for call in calls:
        evidence = tool_evidence(call)
        result = call.get("result") or {}
        if result.get("isError"):
            evidence["success"] = False
        if evidence["success"] and call["tool"] == "get_freshness":
            stamps = _freshness(result)
        tools.append(evidence)
    return dict(thread=thread, reply=reply, tools=tools, freshness=stamps)
