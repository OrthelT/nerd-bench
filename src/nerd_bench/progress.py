"""Read-only progress from runner checkpoints and incremental agent session events."""

from collections import Counter
import curses
from datetime import datetime
import json
import re
import subprocess
import sys
import tempfile
import textwrap
import time

from .config import RunRecord, load_config
from .recordings import session_paths
from .ui import PROMPT_1, PROMPT_2

PHASES = {
    "check": "Check snapshot",
    "analysis": "Analyze market",
    "grade1": "Grade analysis",
    "website": "Build website",
    "viewer": "Review desktop and phone",
    "grade2": "Grade website",
}


def elapsed(start, now):
    minutes, seconds = divmod(max(0, int(now - start)), 60)
    return f"{minutes:02}:{seconds:02}"


class Activity:
    """Read each complete line once. Never display prompts, commands or model text."""

    def __init__(self):
        self.positions = {}
        self.sessions = set()
        self.tools = Counter()
        self.recent = {}
        self.excluded = set()
        self.last = None

    def refresh(self, run: RunRecord):
        start = datetime.fromisoformat(run.launched_at or run.created_at).timestamp()
        for path in session_paths(run):
            try:
                if path in self.excluded or path.stat().st_mtime < start or path.is_symlink():
                    continue
                with path.open("rb") as stream:
                    stream.seek(self.positions.get(path, 0))
                    for raw in stream:
                        if not raw.endswith(b"\n"):
                            break
                        self.positions[path] = stream.tell()
                        try:
                            event = json.loads(raw)
                            if (
                                event["type"] == "session_meta"
                                and event["payload"].get("cwd") != run.workspace_dir
                            ):
                                self.excluded.add(path)
                                break
                            stamp = datetime.fromisoformat(event["timestamp"]).timestamp()
                            if stamp >= start:
                                self.observe(run, path, event, stamp)
                        except (KeyError, ValueError, TypeError, AttributeError):
                            continue
            except OSError:
                continue

    def observe(self, run, path, event, stamp):
        if run.kind == "codex":
            if event["type"] != "event_msg":
                return
            item = event["payload"].get("item", {})
            kind = item.get("type")
            if kind == "UserMessage":
                prompt = "".join(b.get("text", "") for b in item["content"])
                if prompt.strip() in (PROMPT_1, PROMPT_2):
                    self.sessions.add(path)
            if path not in self.sessions:
                return
            if kind == "McpToolCall" and item.get("server") == "wcapi":
                self.record("wcapi." + item["tool"], stamp)
            elif kind in ("CommandExecution", "FileChange"):
                self.record("Command" if kind == "CommandExecution" else "File edit", stamp)
        else:
            if event.get("cwd") != run.workspace_dir or event.get("isSidechain"):
                return
            content = event.get("message", {}).get("content")
            if (
                event["type"] == "user"
                and isinstance(content, str)
                and content.strip() in (PROMPT_1, PROMPT_2)
            ):
                self.sessions.add(path)
            if path not in self.sessions:
                return
            if event["type"] == "assistant" and isinstance(content, list):
                for block in content:
                    if block.get("type") == "tool_use":
                        self.record(block["name"].replace("mcp__wcapi__", "wcapi."), stamp)
        self.last = max(self.last or 0, stamp)

    def record(self, label, stamp):
        if not re.fullmatch(r"[\w. -]{1,80}", label):
            label = "Other tool"
        self.tools[label] += 1
        self.recent[label] = max(stamp, self.recent.get(label, 0))

    def lines(self, run, now):
        state = run.extra.get("auto", {})
        status = run.status_label
        phase = status
        heading = f"{run.run_id}  ·  {run.model_tested or 'default'}"
        if run.launched_at:
            stop = datetime.fromisoformat(run.score.scored_at).timestamp() if run.score else now
            heading += (
                "  ·  " + elapsed(datetime.fromisoformat(run.launched_at).timestamp(), stop) + " since launch"
            )
        yield heading
        if run.score:
            yield f"Scored {run.score.total_score}/20    Analysis {run.score.analysis_score}/12    Website {run.score.website_score}/8"
            yield f"{run.run_dir}/SCORECARD-RESULT.md"
            return
        if status in ("attention", "blocked"):
            yield f"{status.upper()}  {state.get('reason', '')}"
            if status == "attention" and state.get("pending"):
                yield f"Retry may use credits: uv run nerd-bench auto-score {run.run_id} --retry"
            if status == "blocked":
                yield "Check wcapi and start a new run."
            else:
                yield "Watching for a restart in any terminal."
        elif phase in PHASES:
            step = list(PHASES).index(phase) + 1
            line = f"Step {step}/6  {PHASES[phase]}"
            if state.get("phase_started"):
                line += "  ·  " + elapsed(datetime.fromisoformat(state["phase_started"]).timestamp(), now)
            yield line
            if step < 6:
                yield "Next  " + list(PHASES.values())[step]
        else:
            yield status
        if "analysis_score" in state:
            yield f"Analysis graded  {state['analysis_score']}/12"
        if phase in ("grade1", "grade2"):
            yield f"Waiting for {state['evaluator']} · {state['model']}  (5 min limit)"
        if phase in ("analysis", "website"):
            yield "Last agent event  " + (
                elapsed(self.last, now) + " ago" if self.last else "waiting for session log"
            )
        if self.tools:
            wcapi = sum(n for name, n in self.tools.items() if name.startswith("wcapi."))
            yield f"Observed tools  {wcapi} wcapi  ·  {self.tools.total() - wcapi} other"
            for name, stamp in sorted(self.recent.items(), key=lambda x: x[1], reverse=True)[:5]:
                yield f"  {datetime.fromtimestamp(stamp):%H:%M:%S}  {name}  ×{self.tools[name]}"


def display(screen, ids, worker, output):
    screen.timeout(1000)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    monitors = {key: Activity() for key in ids}
    while True:
        cfg = load_config()
        height, width = screen.getmaxyx()
        screen.erase()
        row = 0
        running = worker and worker.poll() is None
        for key, monitor in monitors.items():
            run = cfg.find_run_by_id(key)
            if run and run.extra.get("auto"):
                if run.status_label in ("analysis", "website"):
                    monitor.refresh(run)
                lines = list(monitor.lines(run, time.time()))
            elif worker and not running:
                output.seek(0)
                lines = [key, output.read().strip() or "Worker exited."]
            else:
                lines = [key, "Starting…" if running else "No automatic run found."]
            for i, line in enumerate(lines):
                for part in textwrap.wrap(line, max(1, width - 2)):
                    if row < height - 1 and width > 1:
                        try:
                            screen.addnstr(row, 0, part, width - 1, curses.A_BOLD if i < 2 else 0)
                        except curses.error:
                            pass  # tmux resized the pane mid-draw
                    row += 1
            row += 1
        if width > 1:
            hint = "Live · Ctrl+b d to detach" if running else "Live · Q to close monitor"
            try:
                screen.addnstr(height - 1, 0, hint, width - 1, curses.A_DIM)
            except curses.error:
                pass
        screen.refresh()
        if screen.getch() in (ord("q"), ord("Q")) and not running:
            return


def watch(ids, *, start=False):
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as output:
        worker = None
        if start:
            worker = subprocess.Popen(
                [sys.executable, "-m", "nerd_bench.cli", "auto-score", ids[0]],
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        curses.wrapper(display, ids, worker, output)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--start":
        watch([sys.argv[2]], start=True)
    else:
        watch(sys.argv[1:])
