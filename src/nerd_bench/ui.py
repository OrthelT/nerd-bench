"""Rich-powered terminal UI helpers and keyboard-driven menus."""

from __future__ import annotations

from dataclasses import dataclass
import sys
from typing import Sequence

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Prompt
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

try:
    import termios
    import tty

    _HAS_TERMIOS = True
except ImportError:  # pragma: no cover - Windows fallback
    _HAS_TERMIOS = False

CONNECTION_CHECK_PROMPT = (
    "Call wcapi's get_freshness tool and show me the five table timestamps."
)

ORIGINAL_ANALYSIS = (
    "We're looking at our Saturday market snapshot. Treat 28 November 2026 as today.\n"
    "\n"
    "let's try the wcmkt mcp server. Come up with some challenging analysis, "
    "say modeling doctrine items that are seeing significantly higher market volume "
    "in the last week. Predicting doctrine items likely to run out of stock within "
    "three days, etc."
)

ORIGINAL_WEBSITE = (
    "this is terrific. can you persist this as an artifact I can share with a friend? "
    "Like a website?"
)


PROMPT_1 = ORIGINAL_ANALYSIS + (
    "\n\nSave your complete analysis as analysis.md in the current workspace and "
    "include the same analysis in your reply."
)
PROMPT_2 = ORIGINAL_WEBSITE + (
    "\n\nSave the finished website as a single standalone website.html in the "
    "current workspace. It must open offline. Do not publish it."
)


@dataclass(frozen=True)
class MenuItem:
    """An option in an interactive single- or multi-select menu."""

    value: str
    label: str
    detail: str = ""


def can_use_raw_tty() -> bool:
    """Return True if raw arrow-key terminal navigation is available."""
    return _HAS_TERMIOS and sys.stdin.isatty() and sys.stdout.isatty()


def _read_key() -> str:
    """Read a single keypress (including arrow escape sequences) in raw mode."""
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            seq = sys.stdin.read(1)
            if seq == "[":
                code = sys.stdin.read(1)
                if code == "A":
                    return "up"
                if code == "B":
                    return "down"
            return "esc"
        if ch in ("\r", "\n"):
            return "enter"
        if ch == " ":
            return "space"
        if ch == "\x03":
            raise KeyboardInterrupt
        return ch
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def print_banner(console: Console, subtitle: str) -> None:
    """Render a clean header banner."""
    header = Text()
    header.append("NERD-BENCH", style="bold bright_cyan")
    header.append("  ·  ", style="dim")
    header.append(subtitle, style="bold white")
    console.print()
    console.print(Panel(header, border_style="cyan", padding=(0, 2)))


def _render_multi_select(
    title: str,
    items: Sequence[MenuItem],
    selected: set[int],
    cursor: int,
) -> Panel:
    lines = Text()
    for idx, item in enumerate(items):
        is_cur = idx == cursor
        is_sel = idx in selected
        pointer = "❯ " if is_cur else "  "
        box = "[✓] " if is_sel else "[ ] "
        lines.append(pointer, style="bold bright_cyan" if is_cur else "dim")
        lines.append(box, style="bold green" if is_sel else "dim")
        lines.append(
            item.label,
            style="bold white" if is_cur else ("white" if is_sel else "dim white"),
        )
        if item.detail:
            lines.append(f"  {item.detail}", style="dim")
        if idx < len(items) - 1:
            lines.append("\n")

    lines.append("\n\n")
    lines.append("↑/↓", style="bold cyan")
    lines.append(" move  ·  ", style="dim")
    lines.append("Space", style="bold cyan")
    lines.append(" toggle  ·  ", style="dim")
    lines.append("a", style="bold cyan")
    lines.append(" all/none  ·  ", style="dim")
    lines.append("Enter", style="bold cyan")
    lines.append(" confirm  ·  ", style="dim")
    lines.append("q", style="bold cyan")
    lines.append(" cancel", style="dim")

    return Panel(lines, title=f"[bold]{title}[/bold]", title_align="left", border_style="cyan")


def multi_select(
    console: Console,
    title: str,
    items: Sequence[MenuItem],
    preselected: set[str] | None = None,
) -> list[str] | None:
    """Let the user choose one or more items. Returns None if canceled."""
    if not items:
        return []

    pre = preselected or set()
    selected = {idx for idx, item in enumerate(items) if item.value in pre}

    if can_use_raw_tty():
        cursor = 0
        try:
            with Live(
                _render_multi_select(title, items, selected, cursor),
                console=console,
                auto_refresh=False,
                transient=True,
            ) as live:
                while True:
                    key = _read_key()
                    if key in ("up", "k"):
                        cursor = (cursor - 1) % len(items)
                    elif key in ("down", "j"):
                        cursor = (cursor + 1) % len(items)
                    elif key == "space":
                        if cursor in selected:
                            selected.remove(cursor)
                        else:
                            selected.add(cursor)
                    elif key == "a":
                        if len(selected) == len(items):
                            selected.clear()
                        else:
                            selected = set(range(len(items)))
                    elif key == "enter":
                        return [items[i].value for i in sorted(selected)]
                    elif key in ("q", "esc"):
                        return None
                    live.update(
                        _render_multi_select(title, items, selected, cursor),
                        refresh=True,
                    )
        except KeyboardInterrupt:
            return None

    # Numbered fallback for non-TTY / piped input / Windows without termios
    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column("#", style="bold cyan", width=4)
    table.add_column("Pick", width=4)
    table.add_column("Option", style="bold white")
    table.add_column("Details", style="dim")
    for idx, item in enumerate(items, start=1):
        mark = "[green][✓][/green]" if (idx - 1) in selected else "[dim][ ][/dim]"
        table.add_row(f"{idx}.", mark, item.label, item.detail)

    console.print(Panel(table, title=f"[bold]{title}[/bold]", title_align="left", border_style="cyan"))
    default_str = ",".join(str(i + 1) for i in sorted(selected))
    raw = Prompt.ask(
        "[bold]Choose numbers[/bold] (e.g. 1,2 or 'all')",
        default=default_str,
        console=console,
    ).strip()
    if raw.lower() in ("q", "quit", "cancel"):
        return None
    if raw.lower() == "all":
        return [item.value for item in items]
    if not raw:
        return []
    chosen: list[str] = []
    seen: set[int] = set()
    for part in raw.replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if part.isdigit():
            idx = int(part) - 1
            if 0 <= idx < len(items) and idx not in seen:
                seen.add(idx)
                chosen.append(items[idx].value)
    return chosen


def _render_single_select(
    title: str,
    items: Sequence[MenuItem],
    cursor: int,
) -> Panel:
    lines = Text()
    for idx, item in enumerate(items):
        is_cur = idx == cursor
        pointer = "❯ " if is_cur else "  "
        lines.append(pointer, style="bold bright_cyan" if is_cur else "dim")
        lines.append(item.label, style="bold white" if is_cur else "white")
        if item.detail:
            lines.append(f"  {item.detail}", style="dim")
        if idx < len(items) - 1:
            lines.append("\n")

    lines.append("\n\n")
    lines.append("↑/↓", style="bold cyan")
    lines.append(" move  ·  ", style="dim")
    lines.append("Enter", style="bold cyan")
    lines.append(" select  ·  ", style="dim")
    lines.append("q", style="bold cyan")
    lines.append(" quit", style="dim")

    return Panel(lines, title=f"[bold]{title}[/bold]", title_align="left", border_style="cyan")


def single_select(
    console: Console,
    title: str,
    items: Sequence[MenuItem],
) -> str | None:
    """Let the user pick one item. Returns None if canceled."""
    if not items:
        return None

    if can_use_raw_tty():
        cursor = 0
        try:
            with Live(
                _render_single_select(title, items, cursor),
                console=console,
                auto_refresh=False,
                transient=True,
            ) as live:
                while True:
                    key = _read_key()
                    if key in ("up", "k"):
                        cursor = (cursor - 1) % len(items)
                    elif key in ("down", "j"):
                        cursor = (cursor + 1) % len(items)
                    elif key == "enter":
                        return items[cursor].value
                    elif key in ("q", "esc"):
                        return None
                    live.update(_render_single_select(title, items, cursor), refresh=True)
        except KeyboardInterrupt:
            return None

    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column("#", style="bold cyan", width=4)
    table.add_column("Option", style="bold white")
    table.add_column("Details", style="dim")
    for idx, item in enumerate(items, start=1):
        table.add_row(f"{idx}.", item.label, item.detail)

    console.print(Panel(table, title=f"[bold]{title}[/bold]", title_align="left", border_style="cyan"))
    raw = Prompt.ask("[bold]Choose an option[/bold]", default="1", console=console).strip()
    if raw.lower() in ("q", "quit", "exit"):
        return None
    if raw.isdigit():
        idx = int(raw) - 1
        if 0 <= idx < len(items):
            return items[idx].value
    return None


def print_prompts(console: Console) -> None:
    """Print the benchmark prompts without side borders so they copy cleanly."""
    print_benchmark_walkthrough(console)


def print_benchmark_walkthrough(
    console: Console,
    *,
    display_name: str | None = None,
    agent_key: str | None = None,
    run_id: str | None = None,
    fresh_chat_hint: str = "Start a fresh chat in the agent window before sending Prompt 1.",
    startup_notes: Sequence[str] = (),
) -> None:
    """Print explicit step-by-step instructions to follow in the agent window.

    Prompts are printed without box borders so users can drag-select and copy
    cleanly into the separate agent window.
    """
    window_label = f"the {display_name} window" if display_name else "the agent window"
    target_label = display_name or "the agent"
    console.print()
    console.print(
        f"[bold white]What to do next in {window_label}[/bold white] "
        "[dim](keep this terminal open while you evaluate)[/dim]"
    )
    if startup_notes:
        for note in startup_notes:
            console.print(f"  [yellow]•[/yellow] {note}")

    console.print()
    console.print(
        Rule(
            "[bold cyan]Step 1 · Check the connection (disposable chat)[/bold cyan]",
            align="left",
        )
    )
    console.print(f"[bold]a)[/bold] Paste and send this in {target_label}:\n")
    console.print(CONNECTION_CHECK_PROMPT, markup=False)
    console.print()
    console.print(
        "[bold]b)[/bold] Confirm it makes a real [cyan]wcapi[/cyan] tool call and "
        "[bold]all 5 timestamps start with 2026-11-28[/bold]."
    )
    console.print(
        f"[bold]c)[/bold] Start a fresh chat before continuing: [cyan]{fresh_chat_hint}[/cyan]"
    )

    console.print()
    console.print(
        Rule(
            "[bold cyan]Step 2 · Send Prompt 1 (Analysis)[/bold cyan]",
            align="left",
        )
    )
    console.print("[bold]a)[/bold] In the [bold]fresh chat[/bold], paste and send:\n")
    console.print(PROMPT_1, markup=False)
    console.print()
    console.print(
        "[bold]b)[/bold] Check analysis.md when the agent finishes."
    )

    console.print()
    console.print(
        Rule(
            "[bold cyan]Step 3 · Send Prompt 2 (Website) in the same chat[/bold cyan]",
            align="left",
        )
    )
    console.print("[bold]a)[/bold] Still in the [bold]same chat[/bold], paste and send:\n")
    console.print(PROMPT_2, markup=False)
    console.print()
    console.print(
        "[bold]b)[/bold] [bold]Do not steer the agent[/bold] (no design hints, methods, items, or screenshots)."
    )
    console.print(
        "[bold]c)[/bold] Check website.html in the workspace. No publishing is needed."
    )

    console.print()
    console.print(
        Rule(
            "[bold cyan]Step 4 · Score the run with an AI evaluator[/bold cyan]",
            align="left",
        )
    )
    score_cmd = f"uv run nerd-bench score {run_id}" if run_id else "uv run nerd-bench score"
    console.print(
        "[bold]a)[/bold] Stop at the first complete website delivery."
    )
    console.print(
        f"[bold]b)[/bold] Run [bold green]{score_cmd}[/bold green] to auto-collect workspace "
        "artifacts, grade against [cyan]SCORECARD.md[/cyan] with your configured evaluator, and "
        "record [cyan]score.json[/cyan]."
    )
    console.print(
        "[bold]c)[/bold] [dim](Optional: inspect the website at desktop & phone widths or review "
        "SCORECARD-RESULT.md after scoring.)[/dim]"
    )

    if agent_key and run_id:
        console.print()
        console.print(
            f"[dim]Next run (auto-versions): [bold]uv run nerd-bench --benchmark {agent_key}[/bold]  ·  "
            f"Reopen this workspace: [bold]uv run nerd-bench --benchmark {agent_key} --run {run_id}[/bold][/dim]"
        )
    console.print()


def print_score_result(console: Console, result: object, score_json: object, score_md: object) -> None:
    """Render a structured AI evaluation scorecard nicely in the terminal."""
    from .scorer import ScoreResult

    assert isinstance(result, ScoreResult)
    eval_label = (
        f"{result.evaluator} ({result.evaluator_model})"
        if result.evaluator_model
        else result.evaluator
    )
    tested_label = (
        f"{result.display_name} ({result.model_tested})"
        if result.model_tested
        else result.display_name
    )

    header_table = Table(show_header=False, box=None, padding=(0, 1))
    header_table.add_column("Field", style="bold cyan", width=14)
    header_table.add_column("Value")
    header_table.add_row("Run ID", f"[bold white]{result.run_id}[/bold white]")
    header_table.add_row("Evaluated", tested_label)
    header_table.add_row("Evaluator", eval_label)
    header_table.add_row(
        "Score",
        f"Analysis [bold]{result.analysis_score}/12[/bold]  ·  "
        f"Website [bold]{result.website_score}/8[/bold]  ·  "
        f"Total [bold bright_green]{result.total_score}/20[/bold bright_green]",
    )
    if result.flags:
        header_table.add_row("Flags", f"[yellow]{', '.join(result.flags)}[/yellow]")

    console.print()
    console.print(Panel(header_table, title="[bold]Evaluation Summary[/bold]", title_align="left", border_style="green"))

    table = Table(border_style="cyan", show_lines=True)
    table.add_column("Section", style="dim", width=9)
    table.add_column("Criterion", style="bold white", width=18)
    table.add_column("Score", justify="center", width=7)
    table.add_column("Evidence & Rationale")

    for item in result.criteria:
        if item.score == 2:
            score_str = "[bold green]2/2[/bold green]"
        elif item.score == 1:
            score_str = "[bold yellow]1/2[/bold yellow]"
        else:
            score_str = "[bold red]0/2[/bold red]"
        detail = item.evidence
        if item.rationale:
            detail = f"{detail}\n[dim]{item.rationale}[/dim]" if detail else f"[dim]{item.rationale}[/dim]"
        table.add_row(item.section.title(), item.label, score_str, detail)

    console.print(table)
    if result.summary:
        console.print(
            Panel(result.summary, title="[bold]Judge Summary[/bold]", title_align="left", border_style="dim")
        )
    console.print(f"[dim]Recorded JSON:     {score_json}[/dim]")
    console.print(f"[dim]Recorded Markdown: {score_md}[/dim]\n")
