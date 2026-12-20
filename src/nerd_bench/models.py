"""Discover available models for installed coding agent CLIs."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil
import subprocess
import tomllib


@dataclass(frozen=True)
class ModelOption:
    """A selectable model choice for a coding agent or evaluator CLI."""

    id: str
    label: str
    source: str  # e.g. "current config", "discovered", "alias", "common"


# Curated fallback choices when a CLI does not expose a live model-listing command
CURATED_MODELS: dict[str, tuple[ModelOption, ...]] = {
    "claude": (
        ModelOption("opus", "opus (latest Claude Opus)", "alias"),
        ModelOption("sonnet", "sonnet (latest Claude Sonnet)", "alias"),
        ModelOption("haiku", "haiku (latest Claude Haiku)", "alias"),
        ModelOption("claude-opus-4-6", "claude-opus-4-6", "common"),
        ModelOption("claude-sonnet-4-6", "claude-sonnet-4-6", "common"),
        ModelOption("claude-haiku-4-5", "claude-haiku-4-5", "common"),
    ),
    "codex": (
        ModelOption("gpt-5.4", "gpt-5.4", "common"),
        ModelOption("gpt-5.3-codex", "gpt-5.3-codex", "common"),
        ModelOption("gpt-5.2-codex", "gpt-5.2-codex", "common"),
        ModelOption("o3", "o3", "common"),
        ModelOption("o4-mini", "o4-mini", "common"),
    ),
    "gemini": (
        ModelOption("gemini-2.5-pro", "gemini-2.5-pro", "common"),
        ModelOption("gemini-2.5-flash", "gemini-2.5-flash", "common"),
        ModelOption("gemini-3-pro-preview", "gemini-3-pro-preview", "common"),
        ModelOption("gemini-3-flash-preview", "gemini-3-flash-preview", "common"),
    ),
    "agy": (),
    "opencode": (),
}

CLI_MODEL_FLAGS: dict[str, str] = {
    "claude": "--model",
    "codex": "-m",
    "gemini": "-m",
    "agy": "--model",
    "opencode": "-m",
}


def supports_model_flag(kind: str) -> bool:
    """Return True if nerd-bench can pass a pinned model flag when launching this agent."""
    return kind in CLI_MODEL_FLAGS


def _dedupe(options: list[ModelOption]) -> list[ModelOption]:
    seen: set[str] = set()
    result: list[ModelOption] = []
    for opt in options:
        key = opt.id.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(opt)
    return result


def _discover_claude_local() -> list[ModelOption]:
    found: list[ModelOption] = []
    settings = Path.home() / ".claude" / "settings.json"
    if settings.is_file():
        try:
            data = json.loads(settings.read_text(encoding="utf-8"))
            model = data.get("model")
            if isinstance(model, str) and model.strip():
                found.append(ModelOption(model.strip(), model.strip(), "current config"))
        except (OSError, json.JSONDecodeError):
            pass
    return found


def _discover_codex_local() -> list[ModelOption]:
    found: list[ModelOption] = []
    codex_dir = Path.home() / ".codex"

    cfg_toml = codex_dir / "config.toml"
    if cfg_toml.is_file():
        try:
            data = tomllib.loads(cfg_toml.read_text(encoding="utf-8"))
            model = data.get("model")
            if isinstance(model, str) and model.strip():
                found.append(ModelOption(model.strip(), model.strip(), "current config"))
        except (OSError, tomllib.TOMLDecodeError):
            pass

    cache_file = codex_dir / "models_cache.json"
    if cache_file.is_file():
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            raw_models = data.get("models") if isinstance(data, dict) else data
            if isinstance(raw_models, list):
                for entry in raw_models:
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("visibility") == "hide":
                        continue
                    slug = entry.get("slug") or entry.get("id") or entry.get("model")
                    if isinstance(slug, str) and slug.strip():
                        display = entry.get("display_name") or slug
                        label = f"{slug} ({display})" if display != slug else slug
                        found.append(ModelOption(slug.strip(), label, "discovered"))
        except (OSError, json.JSONDecodeError):
            pass

    return found


def _discover_gemini_local() -> list[ModelOption]:
    found: list[ModelOption] = []
    settings = Path.home() / ".gemini" / "settings.json"
    if settings.is_file():
        try:
            data = json.loads(settings.read_text(encoding="utf-8"))
            raw = data.get("model")
            if isinstance(raw, str) and raw.strip():
                found.append(ModelOption(raw.strip(), raw.strip(), "current config"))
            elif isinstance(raw, dict):
                name = raw.get("name")
                if isinstance(name, str) and name.strip():
                    found.append(ModelOption(name.strip(), name.strip(), "current config"))
        except (OSError, json.JSONDecodeError):
            pass
    return found


def _discover_agy_cli() -> list[ModelOption]:
    exe = shutil.which("agy")
    if not exe:
        return []
    try:
        res = subprocess.run([exe, "models"], capture_output=True, text=True, timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if res.returncode != 0 or not res.stdout.strip():
        return []

    found: list[ModelOption] = []
    glog_re = re.compile(r"^[IWEF]\d{4}\s")
    for raw_line in res.stdout.splitlines():
        line = raw_line.strip()
        if not line or glog_re.match(line):
            continue
        lower = line.lower()
        if lower.startswith(("available", "model", "name", "---", "===", "error", "usage")):
            continue
        # Strip leading bullet/marker (e.g. "* ", "- ", "✓ ")
        cleaned = re.sub(r"^[\*\-•✓❯>]+\s*", "", line).strip()
        if not cleaned:
            continue
        # Split on two+ spaces or tab to separate model ID/name from description
        cols = re.split(r"\s{2,}|\t", cleaned)
        model_id = cols[0].strip()
        if not model_id or len(model_id) > 80:
            continue
        desc = cols[1].strip() if len(cols) > 1 else ""
        label = f"{model_id} — {desc}" if desc else model_id
        found.append(ModelOption(model_id, label, "discovered"))
    return found


def _discover_opencode_cli() -> list[ModelOption]:
    exe = shutil.which("opencode")
    if not exe:
        return []
    try:
        res = subprocess.run([exe, "models"], capture_output=True, text=True, timeout=6)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if res.returncode != 0 or not res.stdout.strip():
        return []

    found: list[ModelOption] = []
    model_re = re.compile(r"^([a-zA-Z0-9._-]+/[a-zA-Z0-9._:@-]+)")
    for raw_line in res.stdout.splitlines():
        line = raw_line.strip()
        match = model_re.match(line)
        if match:
            mid = match.group(1)
            found.append(ModelOption(mid, mid, "discovered"))
    return found[:40]


def discover_models(agent_key: str, *, current_model: str | None = None) -> list[ModelOption]:
    """Discover available models for an agent/evaluator CLI (live + local config + curated)."""
    options: list[ModelOption] = []

    if current_model and current_model.strip():
        cm = current_model.strip()
        options.append(ModelOption(cm, cm, "saved"))

    if agent_key == "claude":
        options.extend(_discover_claude_local())
    elif agent_key == "codex":
        options.extend(_discover_codex_local())
    elif agent_key == "gemini":
        options.extend(_discover_gemini_local())
    elif agent_key == "agy":
        options.extend(_discover_agy_cli())
    elif agent_key == "opencode":
        options.extend(_discover_opencode_cli())

    options.extend(CURATED_MODELS.get(agent_key, ()))
    return _dedupe(options)
