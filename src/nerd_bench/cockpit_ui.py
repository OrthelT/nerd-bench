"""Persistent tmux control panes. Loaded only in the Unix tmux session."""

from __future__ import annotations

import curses
import fcntl
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

from rich.console import Console

from .agents import build_launch_plan
from .config import RunRecord, config_path, load_config, save_config
from .tmux_cockpit import _run_tmux, open_agent_window
from .ui import CONNECTION_CHECK_PROMPT, PROMPT_1, PROMPT_2, MenuItem, single_select

PROMPTS = (CONNECTION_CHECK_PROMPT, PROMPT_1, PROMPT_2)
ACTIONS = (
    ("1", "Check       [Copy]"),
    ("2", "Analysis    [Copy]"),
    ("3", "Website     [Copy]"),
    ("a", "New auto-score run"),
    ("s", "Run scorer"),
    ("n", "New agent window"),
    ("h", "Help"),
    ("c", "Commands"),
    ("r", "Resize panes"),
)
HELP = """Click a row or use arrows and Enter. Select a prompt and press P to preview it.

1. Copy Check, focus the agent, then press Ctrl+b ] to paste. Submit it. Verify a real freshness call and five dates of 2026-11-28.
2. Start a fresh chat. Send Analysis. Check analysis.md before copying Website.
3. Send Website in the same chat. Stop at first complete delivery.
4. Select the run in Scores and press S. Press D to read the saved scorecard.

A starts a new unattended run using model credits. D shows progress and recovery. N adds a run in a new window. Z toggles zoom. Ctrl+b d detaches."""
COMMANDS = """Ctrl+b ]   Paste last copy
Ctrl+b =   Pick named buffer
Ctrl+b o   Next pane
Ctrl+b w   Pick window
Ctrl+b z   Toggle zoom
Ctrl+b d   Detach

uv run nerd-bench runs
uv run nerd-bench prompts
uv run nerd-bench score
uv run nerd-bench tmux attach
uv run nerd-bench tmux config"""
RESIZE = """Drag a pane border or use these keys in either panel.

+ / -   Wider / narrower
] / [   Taller / shorter
Z       Toggle zoom

Height adjusts the bottom row when agents share this window."""


def tmux(*args: str) -> str:
    return _run_tmux(["tmux", *args]).stdout.strip()


def copy_prompt(prompt: str) -> str:
    # An unnamed buffer is immediately available through prefix + ].
    tmux("set-buffer", "-w", prompt)
    for name, args in (("wl-copy", []), ("pbcopy", []), ("xclip", ["-selection", "clipboard"])):
        if shutil.which(name):
            try:
                subprocess.run(
                    [name, *args],
                    input=prompt,
                    text=True,
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
                return "Copied · Ctrl+b ]"
            except (OSError, subprocess.SubprocessError):
                continue
    return "tmux copy · Ctrl+b ]"


def spawn(console: Console, session: str, automatic: bool = False) -> None:
    from .cli import _auto_plan, _resolve_run_for_benchmark

    cfg = load_config()
    choices = [MenuItem(key, agent.display_name, key) for key, agent in sorted(cfg.agents.items())]
    if automatic:
        choices = [item for item in choices if cfg.agents[item.value].kind in ("codex", "claude")]
        if not cfg.default_evaluator_model or not cfg.default_evaluator:
            console.print("Configure an evaluator and model with setup first.")
            return
    if not choices:
        console.print("Run nerd-bench setup to add agents.")
        return
    title = "Start auto-score (uses agent and evaluator credits)" if automatic else "Launch in a new window"
    choice = single_select(console, title, choices + [MenuItem("", "Cancel")])
    if not choice:
        return
    run = _resolve_run_for_benchmark(console, cfg, choice, fresh=False, reopen_run=None)
    if run:
        plan = _auto_plan(run) if automatic else build_launch_plan(run)
        open_agent_window(["tmux"], session, run, plan)
        if not automatic:
            run.mark_launched()
            save_config(cfg)
        console.print(f"Started {run.run_id}. Select its tab or press Ctrl+b w.")


def interact(pane: str, action: str, run_id: str | None) -> None:
    """Temporarily give the existing interactive CLI the full terminal."""
    from .cli import run_score

    session, zoom = tmux(
        "display-message", "-p", "-t", pane, "#{session_id} #{window_zoomed_flag}"
    ).split()
    curses.def_prog_mode()
    curses.endwin()
    try:
        if zoom == "0":
            tmux("resize-pane", "-Z", "-t", pane)
        console = Console()
        console.clear()
        try:
            # Both panels can initiate a read/modify/write of the same run history.
            with config_path().with_suffix(".cockpit.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if action in ("a", "n"):
                    spawn(console, session, action == "a")
                else:
                    if run_score(console, run_ref=run_id) == 130:
                        return
        except BlockingIOError:
            console.print("Finish the active scoring or launch dialog first.")
        except (OSError, RuntimeError, ValueError) as exc:
            console.print(str(exc), markup=False)
        input("\nEnter to return to the cockpit ")
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        if (
            zoom == "0"
            and tmux("display-message", "-p", "-t", pane, "#{window_zoomed_flag}") == "1"
        ):
            tmux("resize-pane", "-Z", "-t", pane)
        curses.reset_prog_mode()
        curses.flushinp()


def history() -> list[RunRecord]:
    runs = [r for agent in load_config().agents.values() for r in agent.runs]
    return sorted(runs, key=lambda r: (r.is_used, r.launched_at or r.created_at), reverse=True)


def score_line(run: RunRecord | None, width: int) -> str:
    """Use matching columns for the header and the run rows."""
    if run is None:
        name, status, total, breakdown, model = "RUN", "STATUS", "TOTAL", "ANALYSIS  SITE", "MODEL"
    else:
        name = run.run_id
        status = run.status_label.split(" ")[0]
        model = run.model_tested or "default"
        total = breakdown = "—"
        state = run.extra.get("auto", {})
        if "analysis_score" in state:
            breakdown = f"{state['analysis_score']:>2}/12     —"
        if run.score:
            total = f"{run.score.total_score}/20"
            breakdown = f"{run.score.analysis_score:>2}/12     {run.score.website_score}/8"
    if width < 50:
        return f"{name:<12} {status:<8} {total:>5}  {model}"
    prefix = f"{name:<16} {status:<9} {total:>5}  "
    if width >= 74:
        prefix += f"{breakdown:<16}"
    return prefix + model


def details(run: RunRecord) -> str:
    info = (
        f"{run.run_id} · {run.status_label}\n{run.model_tested or 'default'}\n{run.workspace_dir}"
    )
    if state := run.extra.get("auto"):
        info += f"\n{state['protocol']} · {state.get('reason', '')}"
        info += f"\nLast completed phase: {state.get('completed', 'none')}"
        if run.status_label in ("analysis", "website", "grade1", "grade2", "viewer", "check"):
            info += f"\nFollow live: uv run nerd-bench watch {run.run_id}"
        elif not run.score:
            info += f"\nInspect {run.run_dir}/outputs"
            if run.status_label == "blocked":
                info += f"\nCheck MCP and start a new run with nerd-bench auto-score {run.agent}"
            else:
                info += f"\nResume: nerd-bench auto-score {run.run_id}"
                if state.get("pending"):
                    info += " --retry (may spend credits)"
    if run.score:
        info += f"\nAnalysis {run.score.analysis_score} · Website {run.score.website_score}"
        path = Path(run.run_dir) / "SCORECARD-RESULT.md"
        if path.is_file():
            info += "\n\n" + path.read_text(encoding="utf-8", errors="replace")
    return info


def resize(pane: str, key: str, width: int, height: int) -> None:
    if key == "z":
        tmux("resize-pane", "-Z", "-t", pane)
    elif key in ("+", "-"):
        tmux("resize-pane", "-t", pane, "-x", str(max(18, width + (4 if key == "+" else -4))))
    else:
        tmux("resize-pane", "-t", pane, "-y", str(max(6, height + (2 if key == "]" else -2))))


def panel(screen: curses.window, scores: bool) -> None:
    pane = os.environ["TMUX_PANE"]
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    curses.mousemask(curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED)
    curses.mouseinterval(0)
    curses.set_escdelay(30)
    screen.timeout(1000)
    accent = curses.A_BOLD
    if curses.has_colors():
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_CYAN, -1)
        accent |= curses.color_pair(1)
    selected = offset = 0
    selected_id = None
    page = message = ""
    previous_width = None
    while True:
        height, width = screen.getmaxyx()
        # A detached session can shrink by hundreds of columns on first attach.
        pane_width = os.get_terminal_size().columns
        if not scores and pane_width < 20 and pane_width != previous_width:
            try:
                if int(tmux("display-message", "-p", "-t", pane, "#{window_width}")) >= 60:
                    tmux("resize-pane", "-t", pane, "-x", "26")
            except (ValueError, RuntimeError):
                pass
        previous_width = pane_width
        first_row = 2 if scores and not page else 1
        visible = max(1, height - first_row - 1)
        screen.erase()

        def line(y: int, text: str, style: int = 0) -> None:
            try:
                screen.addnstr(y, 0, text, max(0, width - 1), style)
            except curses.error:
                pass  # Terminal resized during redraw.

        if page:
            rows = [
                part
                for paragraph in page.splitlines()
                for part in (textwrap.wrap(paragraph, max(1, width - 2)) or [""])
            ]
            offset = min(max(0, offset), max(0, len(rows) - visible))
            line(0, " [Back]  ↑↓ Scroll", accent)
            for i, row in enumerate(rows[offset : offset + visible]):
                line(i + 1, row)
            line(height - 1, " Esc · Back", accent)
        else:
            runs = history() if scores else []
            if scores:
                selected = next(
                    (i for i, r in enumerate(runs) if r.run_id == selected_id), selected
                )
                rows = [score_line(r, width) for r in runs]
                heading = f" RUNS {len(runs)}   [S] Score   [D] Details   [N] New"
                line(0, heading, accent)
                line(1, "  " + score_line(None, width), curses.A_BOLD)
                if not rows:
                    line(first_row, " No runs yet")
            else:
                rows = [f" {key.upper()}  {label}" for key, label in ACTIONS]
                line(0, " BENCHMARK", accent)
            selected = max(0, min(selected, len(rows) - 1))
            selected_id = runs[selected].run_id if runs else None
            offset = max(0, selected - visible + 1)
            for i, row in enumerate(rows[offset : offset + visible]):
                active = i + offset == selected
                line(
                    i + first_row,
                    ("> " if active else "  ") + row,
                    curses.A_REVERSE if active else 0,
                )
            hint = (
                " ↑↓ Select · Enter Score · R Resize · H Help"
                if scores
                else " ↑↓ Enter · P Preview"
            )
            line(height - 1, message or hint, accent)
        screen.refresh()
        try:
            code = screen.getch()
        except KeyboardInterrupt:
            page = ""
            continue
        if code in (-1, curses.KEY_RESIZE):
            continue
        message = ""
        key = chr(code).lower() if 0 <= code < 256 else ""
        if code == curses.KEY_MOUSE:
            try:
                _, x, y, _, _ = curses.getmouse()
            except curses.error:
                continue
            if page:
                key = "q"
            elif scores and y == 0:
                key = ""
                for action in ("[S] Score", "[D] Details", "[N] New"):
                    if heading.index(action) <= x < heading.index(action) + len(action):
                        key = action[1].lower()
            elif first_row <= y < first_row + visible and offset + y - first_row < len(rows):
                selected = offset + y - first_row
                selected_id = runs[selected].run_id if runs else None
                key = "" if scores else "\n"
            else:
                continue
        if code in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_NPAGE, curses.KEY_PPAGE) or key in (
            "j",
            "k",
        ):
            step = visible if code in (curses.KEY_NPAGE, curses.KEY_PPAGE) else 1
            if code in (curses.KEY_UP, curses.KEY_PPAGE) or key == "k":
                step = -step
            if page:
                offset += step
            else:
                selected += step
                selected_id = None
            continue
        try:
            if key in ("+", "-", "[", "]", "z"):
                resize(pane, key, width, height)
            elif page:
                if key in ("q", "\x1b", "\n", "\r"):
                    page, offset = "", 0
            else:
                if key in ("\n", "\r") or code == curses.KEY_ENTER:
                    key = "s" if scores else ACTIONS[selected][0]
                if key in ("1", "2", "3"):
                    message = copy_prompt(PROMPTS[int(key) - 1])
                elif key == "p" and not scores and selected < 3:
                    page = PROMPTS[selected]
                elif key in ("h", "c", "r"):
                    page = {"h": HELP, "c": COMMANDS, "r": RESIZE}[key]
                elif key == "d" and selected_id:
                    page = details(runs[selected])
                elif key in ("a", "n", "s"):
                    interact(pane, key, selected_id)
                    screen.clearok(True)
                if page:
                    offset = 0
        except (OSError, RuntimeError) as exc:
            page, offset = str(exc), 0


if __name__ == "__main__":
    curses.wrapper(panel, sys.argv[1] == "scores")
