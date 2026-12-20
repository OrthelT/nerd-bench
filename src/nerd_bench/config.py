"""Persistent local configuration and versioned run tracking for nerd-bench."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Any

from . import __version__

SNAPSHOT_DATE = "2026-11-28"


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def config_path() -> Path:
    """Return the path to the local nerd-bench configuration file."""
    override = os.environ.get("NERD_BENCH_CONFIG")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "nerd-bench" / "config.json"


def default_runs_dir() -> Path:
    """Return the default directory for benchmark run workspaces."""
    return Path.home() / "nerd-runs"


def slugify(name: str) -> str:
    """Turn an arbitrary agent name into a safe filesystem/CLI slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "agent"


@dataclass
class RunScoreSummary:
    """Compact score summary persisted on a RunRecord for quick status & history."""

    analysis_score: int
    website_score: int
    total_score: int
    evaluator: str
    evaluator_model: str | None = None
    scored_at: str = field(default_factory=utc_now)
    score_file: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunScoreSummary:
        return cls(
            analysis_score=int(data["analysis_score"]),
            website_score=int(data["website_score"]),
            total_score=int(data["total_score"]),
            evaluator=data.get("evaluator", "unknown"),
            evaluator_model=data.get("evaluator_model"),
            scored_at=data.get("scored_at", ""),
            score_file=data.get("score_file"),
        )


@dataclass
class RunRecord:
    """A single versioned benchmark run for a coding agent."""

    version: int
    run_id: str
    agent: str
    display_name: str
    kind: str
    run_dir: str
    workspace_dir: str
    market_dir: str
    mcp_config: str
    benchmark_version: str = __version__
    snapshot_date: str = SNAPSHOT_DATE
    model_tested: str | None = None
    launch_command: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)
    launched_at: str | None = None
    score: RunScoreSummary | None = None

    @property
    def version_tag(self) -> str:
        return f"v{self.version}"

    @property
    def is_valid(self) -> bool:
        return Path(self.workspace_dir).is_dir() and Path(self.market_dir).is_dir()

    @property
    def is_used(self) -> bool:
        return self.launched_at is not None

    @property
    def status_label(self) -> str:
        if not self.is_valid:
            return "missing"
        if self.score is not None:
            return f"scored ({self.score.total_score}/20)"
        return "launched" if self.is_used else "ready"

    def write_manifest(self) -> Path:
        """Write run metadata to <run_dir>/run.json (outside wcapi/)."""
        manifest = Path(self.run_dir) / "run.json"
        if Path(self.run_dir).is_dir():
            manifest.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
        return manifest

    def mark_launched(self) -> None:
        """Record that this versioned run has been started."""
        if self.launched_at is None:
            self.launched_at = utc_now()
        self.write_manifest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunRecord:
        version = int(data.get("version", 1))
        agent = data["agent"]
        raw_score = data.get("score")
        score = RunScoreSummary.from_dict(raw_score) if isinstance(raw_score, dict) else None
        return cls(
            version=version,
            run_id=data.get("run_id", f"{agent}-v{version}"),
            agent=agent,
            display_name=data.get("display_name", agent),
            kind=data.get("kind", "generic"),
            run_dir=data["run_dir"],
            workspace_dir=data["workspace_dir"],
            market_dir=data["market_dir"],
            mcp_config=data["mcp_config"],
            benchmark_version=data.get("benchmark_version", __version__),
            snapshot_date=data.get("snapshot_date", SNAPSHOT_DATE),
            model_tested=data.get("model_tested"),
            launch_command=data.get("launch_command"),
            extra=dict(data.get("extra", {})),
            created_at=data.get("created_at", ""),
            launched_at=data.get("launched_at"),
            score=score,
        )


@dataclass
class AgentProfile:
    """Saved profile and versioned run history for a single agent."""

    agent: str
    display_name: str
    kind: str
    default_model: str | None = None
    launch_command: str | None = None
    runs: list[RunRecord] = field(default_factory=list)

    @property
    def latest_run(self) -> RunRecord | None:
        return self.runs[-1] if self.runs else None

    @property
    def next_version(self) -> int:
        if not self.runs:
            return 1
        return max(r.version for r in self.runs) + 1

    def add_run(self, run: RunRecord) -> None:
        self.runs = [r for r in self.runs if r.version != run.version]
        self.runs.append(run)
        self.runs.sort(key=lambda r: r.version)

    def get_run(self, version_ref: str | int) -> RunRecord | None:
        """Find a run by integer version, 'v1', or run_id."""
        if isinstance(version_ref, int):
            target = version_ref
        else:
            raw = version_ref.strip().lower()
            for run in self.runs:
                if run.run_id.lower() == raw or run.version_tag.lower() == raw:
                    return run
            cleaned = raw.lstrip("v")
            if not cleaned.isdigit():
                return None
            target = int(cleaned)
        for run in self.runs:
            if run.version == target:
                return run
        return None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentProfile:
        runs = [RunRecord.from_dict(r) for r in data.get("runs", [])]
        runs.sort(key=lambda r: r.version)
        return cls(
            agent=data["agent"],
            display_name=data.get("display_name", data["agent"]),
            kind=data.get("kind", "generic"),
            default_model=data.get("default_model"),
            launch_command=data.get("launch_command"),
            runs=runs,
        )


def default_tmux_conf_path() -> Path:
    """Return the default path for the generated nerd-bench tmux.conf."""
    return config_path().parent / "tmux.conf"


@dataclass
class TmuxSettings:
    """Saved preferences for the tmux multi-run benchmark cockpit."""

    session_name: str = "nerd-bench"
    layout: str = "dashboard"  # dashboard, windows or grid
    default_agents: list[str] = field(default_factory=list)
    inherit_user_tmux_conf: bool = True
    config_file: str = ""

    def resolved_config_file(self) -> Path:
        if self.config_file:
            return Path(self.config_file).expanduser()
        return default_tmux_conf_path()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TmuxSettings:
        return cls(
            session_name=data.get("session_name", "nerd-bench"),
            layout=data.get("layout", "dashboard"),
            default_agents=list(data.get("default_agents", [])),
            inherit_user_tmux_conf=bool(data.get("inherit_user_tmux_conf", True)),
            config_file=str(data.get("config_file", "")),
        )


@dataclass
class BenchConfig:
    """Saved nerd-bench setup state and versioned run registry."""

    runs_dir: str = field(default_factory=lambda: str(default_runs_dir()))
    agents: dict[str, AgentProfile] = field(default_factory=dict)
    default_evaluator: str | None = None
    default_evaluator_model: str | None = None
    tmux: TmuxSettings = field(default_factory=TmuxSettings)

    def find_run_by_id(self, run_id: str) -> RunRecord | None:
        """Find a run across all agents by run_id (e.g. 'claude-v1')."""
        needle = run_id.strip().lower()
        for profile in self.agents.values():
            for run in profile.runs:
                if run.run_id.lower() == needle:
                    return run
        return None

    def get_profile(self, query: str) -> AgentProfile | None:
        """Look up a configured agent profile by key, slug, display name, or kind."""
        key = query.strip().lower()
        if key in self.agents:
            return self.agents[key]
        slug = slugify(query)
        if slug in self.agents:
            return self.agents[slug]
        for profile in self.agents.values():
            if profile.display_name.lower() == key or profile.kind.lower() == key:
                return profile
        return None

    def register_run(self, run: RunRecord) -> AgentProfile:
        """Add a versioned run to its agent profile, creating the profile if needed."""
        profile = self.agents.get(run.agent)
        if profile is None:
            profile = AgentProfile(
                agent=run.agent,
                display_name=run.display_name,
                kind=run.kind,
                default_model=run.model_tested,
                launch_command=run.launch_command,
            )
            self.agents[run.agent] = profile
        else:
            profile.display_name = run.display_name
            profile.kind = run.kind
            if run.launch_command is not None:
                profile.launch_command = run.launch_command
        profile.add_run(run)
        return profile


def load_config() -> BenchConfig:
    """Load saved configuration, migrating older single-run format if present."""
    path = config_path()
    if not path.is_file():
        return BenchConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return BenchConfig()

    agents: dict[str, AgentProfile] = {}
    if "agents" in raw:
        for key, val in raw.get("agents", {}).items():
            try:
                agents[key] = AgentProfile.from_dict(val)
            except KeyError:
                continue
    elif "environments" in raw:
        # Graceful migration from unversioned format
        for key, val in raw.get("environments", {}).items():
            try:
                run = RunRecord.from_dict(val)
                agents[key] = AgentProfile(
                    agent=run.agent,
                    display_name=run.display_name,
                    kind=run.kind,
                    launch_command=run.launch_command,
                    runs=[run],
                )
            except KeyError:
                continue

    raw_tmux = raw.get("tmux")
    tmux_settings = TmuxSettings.from_dict(raw_tmux) if isinstance(raw_tmux, dict) else TmuxSettings()

    return BenchConfig(
        runs_dir=raw.get("runs_dir", str(default_runs_dir())),
        agents=agents,
        default_evaluator=raw.get("default_evaluator"),
        default_evaluator_model=raw.get("default_evaluator_model"),
        tmux=tmux_settings,
    )


def save_config(cfg: BenchConfig) -> Path:
    """Persist configuration and run history to disk."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "runs_dir": cfg.runs_dir,
        "default_evaluator": cfg.default_evaluator,
        "default_evaluator_model": cfg.default_evaluator_model,
        "tmux": asdict(cfg.tmux),
        "agents": {k: asdict(v) for k, v in cfg.agents.items()},
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def next_versioned_run_dir(
    runs_dir: Path,
    slug: str,
    start_version: int = 1,
) -> tuple[int, Path]:
    """Pick the next unused <runs_dir>/<slug>/vN directory and return (version, path)."""
    base = runs_dir.expanduser().resolve() / slug
    version = max(1, start_version)
    while version < 10_000:
        candidate = base / f"v{version}"
        if not candidate.exists():
            return version, candidate
        version += 1
    raise RuntimeError(f"Could not find an unused version folder for '{slug}' in {base}")
