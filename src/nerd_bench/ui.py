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

PROMPT_1 = (
    "We're looking at our Saturday market snapshot. Treat 28 November 2026 as today.\n"
    "\n"
    "let's dogfood our own mcp server. Come up with some challenging analysis, "
    "say modeling doctrine items that are seeing significantly higher market volume "
    "in the last week. Predicting doctrine items likely to run out of stock within "
    "three days, etc."
)

PROMPT_2 = (
    "this is terrific. can you persist this as an artifact I can share with a friend? "
    "Like a website?"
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
    console.print()
    console.print(Rule("[bold cyan]1. Disposable connection check[/bold cyan]", align="left"))
    console.print(CONNECTION_CHECK_PROMPT, markup=False)
    console.print(
        "[dim]Verify a real tool call and that all 5 timestamps start with 2026-11-28, "
        "then open a fresh chat.[/dim]"
    )

    console.print()
    console.print(Rule("[bold cyan]2. Prompt 1 — Analysis[/bold cyan]", align="left"))
    console.print(PROMPT_1, markup=False)
    console.print(
        "[dim]Score rows 1–6 of SCORECARD.md before sending Prompt 2 in the same chat.[/dim]"
    )

    console.print()
    console.print(Rule("[bold cyan]3. Prompt 2 — Website[/bold cyan]", align="left"))
    console.print(PROMPT_2, markup=False)
    console.print(
        "[dim]Do not steer the design. If asked about public sharing: "
        "\"data isn't sensitive\" / \"sure\" (or accept standalone HTML).[/dim]"
    )
    console.print()
