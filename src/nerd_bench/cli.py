"""Command-line interface for nerd-bench setup and versioned benchmark launches."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from . import __version__
from .agents import (
    DetectedAgent,
    build_launch_plan,
    configure_agent_environment,
    detect_installed_agents,
    resolve_known_spec,
)
from .config import (
    AgentProfile,
    BenchConfig,
    RunRecord,
    load_config,
    next_versioned_run_dir,
    save_config,
    slugify,
)
from .env import find_repo_root, prepare_run, validate_runs_dir, verify_run
from .ui import (
    MenuItem,
    multi_select,
    print_banner,
    print_prompts,
    single_select,
)

ADD_OTHER_VALUE = "__add_other__"


def _create_versioned_run(
    console: Console,
    *,
    cfg: BenchConfig,
    runs_dir: Path,
    repo_root: Path,
    kind: str,
    display_name: str,
    agent_key: str | None = None,
    custom_launch_command: str | None = None,
) -> RunRecord:
    """Prepare, verify, and configure the next versioned run for an agent."""
    slug = agent_key or slugify(display_name)
    existing = cfg.agents.get(slug)
    start_version = existing.next_version if existing else 1
    version, dest = next_versioned_run_dir(runs_dir, slug, start_version=start_version)
    tag = f"{slug}-v{version}"

    with console.status(
        f"[cyan]Preparing workspace & local market for [bold]{display_name}[/bold] ({tag})…[/cyan]",
        spinner="dots",
    ) as status:
        info = prepare_run(dest, repo_root=repo_root)
        status.update(
            f"[cyan]Verifying local MCP server (16 tools) for [bold]{tag}[/bold]…[/cyan]"
        )
        verify_msg = verify_run(info, repo_root=repo_root)
        status.update(f"[cyan]Configuring MCP for [bold]{tag}[/bold]…[/cyan]")
        record, notes = configure_agent_environment(
            kind=kind,
            info=info,
            version=version,
            agent_key=slug,
            display_name=display_name,
            custom_launch_command=custom_launch_command,
        )

    cfg.register_run(record)
    console.print(
        f"  [bold green]✓[/bold green] [bold]{display_name}[/bold] "
        f"[cyan]{record.version_tag}[/cyan] → [cyan]{dest}[/cyan]"
    )
    console.print(f"    [dim]{verify_msg}[/dim]")
    for note in notes:
        console.print(f"    [dim]{note}[/dim]")
    return record


def _prompt_runs_dir(
    console: Console,
    cfg: BenchConfig,
    repo_root: Path,
    preset: str | None,
) -> Path:
    """Ask the user for the directory where versioned eval runs will live."""
    if preset:
        return validate_runs_dir(Path(preset), repo_root)

    default_path = cfg.runs_dir
    while True:
        raw = Prompt.ask(
            "[bold]Path for eval runs[/bold]",
            default=default_path,
            console=console,
        ).strip()
        if not raw:
            raw = default_path
        try:
            return validate_runs_dir(Path(raw), repo_root)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")


def _prompt_custom_agents(console: Console) -> list[tuple[str, str | None]]:
    """Ask the user for one or more undetected/custom agents to set up generically."""
    custom: list[tuple[str, str | None]] = []
    while True:
        name = Prompt.ask(
            "[bold]Agent name[/bold] [dim](e.g. windsurf, goose, cline — blank to finish)[/dim]",
            default="",
            console=console,
        ).strip()
        if not name:
            break
        launch_cmd = Prompt.ask(
            f"[bold]Optional launch command for {name}[/bold] [dim](Enter for manual launch)[/dim]",
            default="",
            console=console,
        ).strip()
        custom.append((name, launch_cmd or None))
        if not Confirm.ask("Add another custom agent?", default=False, console=console):
            break
    return custom


def run_setup(console: Console, runs_dir_arg: str | None = None) -> int:
    """Interactive setup wizard (`uv run nerd-bench setup`)."""
    print_banner(console, "Environment Setup")

    try:
        repo_root = find_repo_root()
    except RuntimeError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1

    cfg = load_config()
    try:
        runs_dir = _prompt_runs_dir(console, cfg, repo_root, runs_dir_arg)
    except (ValueError, KeyboardInterrupt, EOFError) as exc:
        if isinstance(exc, ValueError):
            console.print(f"[bold red]Error:[/bold red] {exc}")
            return 1
        console.print("\n[dim]Setup canceled.[/dim]")
        return 130

    runs_dir.mkdir(parents=True, exist_ok=True)
    cfg.runs_dir = str(runs_dir)

    detected: list[DetectedAgent] = detect_installed_agents()
    console.print()
    if detected:
        table = Table(title="Detected coding agents", border_style="dim", title_justify="left")
        table.add_column("Agent", style="bold white")
        table.add_column("CLI key", style="cyan")
        table.add_column("Found at", style="dim")
        table.add_column("MCP setup", style="green")
        for item in detected:
            table.add_row(
                item.spec.display_name,
                item.spec.key,
                item.executable,
                item.spec.description,
            )
        console.print(table)
    else:
        console.print(
            "[yellow]No known coding agents were detected on PATH.[/yellow] "
            "You can still configure a generic environment for any agent below."
        )

    console.print()
    menu_items: list[MenuItem] = []
    for item in detected:
        existing = cfg.agents.get(item.spec.key)
        next_ver = f"v{existing.next_version}" if existing else "v1"
        menu_items.append(
            MenuItem(
                value=item.spec.key,
                label=item.spec.display_name,
                detail=f"({item.spec.key}, {next_ver}) · {item.spec.description}",
            )
        )
    menu_items.append(
        MenuItem(
            value=ADD_OTHER_VALUE,
            label="Add another agent…",
            detail="Create a generic eval environment + wcapi.json for any other client",
        )
    )

    preselected = (
        {item.spec.key for item in detected}
        if detected
        else {ADD_OTHER_VALUE}
    )

    selection = multi_select(
        console,
        "Select agents to configure",
        menu_items,
        preselected=preselected,
    )
    if selection is None:
        console.print("[dim]Setup canceled.[/dim]")
        return 130

    chosen_known = [key for key in selection if key != ADD_OTHER_VALUE]
    custom_agents: list[tuple[str, str | None]] = []
    if ADD_OTHER_VALUE in selection or not chosen_known:
        if not selection:
            console.print("[yellow]No agents selected.[/yellow]")
            return 0
        console.print()
        custom_agents = _prompt_custom_agents(console)

    if not chosen_known and not custom_agents:
        console.print("[yellow]Nothing selected to configure.[/yellow]")
        return 0

    console.print()
    console.print("[bold]Building versioned eval environments…[/bold]")
    configured: list[RunRecord] = []
    detected_by_key = {item.spec.key: item for item in detected}

    for key in chosen_known:
        spec = detected_by_key[key].spec
        try:
            rec = _create_versioned_run(
                console,
                cfg=cfg,
                runs_dir=runs_dir,
                repo_root=repo_root,
                kind=spec.key,
                display_name=spec.display_name,
                agent_key=spec.key,
            )
            configured.append(rec)
        except Exception as exc:
            console.print(f"  [bold red]✗[/bold red] [bold]{spec.display_name}[/bold]: {exc}")

    for name, launch_cmd in custom_agents:
        known = resolve_known_spec(name)
        kind = known.key if known else "generic"
        agent_key = known.key if known else slugify(name)
        display = known.display_name if known else name
        try:
            rec = _create_versioned_run(
                console,
                cfg=cfg,
                runs_dir=runs_dir,
                repo_root=repo_root,
                kind=kind,
                display_name=display,
                agent_key=agent_key,
                custom_launch_command=launch_cmd,
            )
            configured.append(rec)
        except Exception as exc:
            console.print(f"  [bold red]✗[/bold red] [bold]{display}[/bold]: {exc}")

    saved_path = save_config(cfg)
    console.print()

    if not configured:
        console.print("[bold red]No environments were created.[/bold red]")
        return 1

    summary = Table(title="Ready to benchmark", border_style="green", title_justify="left")
    summary.add_column("Run ID", style="bold cyan")
    summary.add_column("Agent", style="bold white")
    summary.add_column("Launch command", style="green")
    summary.add_column("Workspace", style="dim")
    for rec in configured:
        summary.add_row(
            rec.run_id,
            rec.display_name,
            f"uv run nerd-bench --benchmark {rec.agent}",
            rec.workspace_dir,
        )
    console.print(summary)
    console.print(f"[dim]Config saved to {saved_path}[/dim]")
    console.print(
        "[dim]Subsequent [bold]--benchmark <agent>[/bold] runs automatically increment versions "
        "(v1 → v2 → v3…). Use [bold]--resume[/bold] to reopen an existing run.[/dim]\n"
    )
    return 0


def _resolve_run_for_benchmark(
    console: Console,
    cfg: BenchConfig,
    agent_query: str,
    *,
    fresh: bool,
    resume: str | None,
) -> RunRecord | None:
    """Resolve which versioned run to launch, auto-versioning when prior runs were used."""
    repo_root = find_repo_root()
    runs_dir = validate_runs_dir(Path(cfg.runs_dir), repo_root)
    runs_dir.mkdir(parents=True, exist_ok=True)
    profile = cfg.get_profile(agent_query)

    if resume is not None:
        if profile is None or not profile.runs:
            console.print(f"[yellow]No existing runs found for '{agent_query}' to resume.[/yellow]")
            return None
        target = profile.latest_run if resume == "latest" else profile.get_run(resume)
        if target is None:
            available = ", ".join(r.version_tag for r in profile.runs)
            console.print(
                f"[yellow]Run '{resume}' not found for {profile.display_name}.[/yellow] "
                f"Available versions: [cyan]{available}[/cyan]"
            )
            return None
        if not target.is_valid:
            console.print(
                f"[red]Run {target.run_id} workspace no longer exists on disk "
                f"({target.workspace_dir}).[/red]"
            )
            return None
        return target

    if profile is not None:
        latest = profile.latest_run
        if latest and latest.is_valid and not latest.is_used and not fresh:
            return latest

        if latest and latest.is_used and not fresh:
            console.print(
                f"[cyan]Previous run [bold]{latest.run_id}[/bold] was already launched — "
                f"auto-creating [bold]{profile.agent}-v{profile.next_version}[/bold]…[/cyan]"
            )
        elif fresh:
            console.print(
                f"[cyan]Creating fresh versioned run "
                f"[bold]{profile.agent}-v{profile.next_version}[/bold]…[/cyan]"
            )
        elif latest and not latest.is_valid:
            console.print(
                f"[yellow]Previous run {latest.run_id} is missing — "
                f"creating [bold]{profile.agent}-v{profile.next_version}[/bold]…[/yellow]"
            )

        rec = _create_versioned_run(
            console,
            cfg=cfg,
            runs_dir=runs_dir,
            repo_root=repo_root,
            kind=profile.kind,
            display_name=profile.display_name,
            agent_key=profile.agent,
            custom_launch_command=profile.launch_command,
        )
        save_config(cfg)
        return rec

    # Not yet configured
    spec = resolve_known_spec(agent_query)
    if spec:
        console.print(
            f"[yellow]{spec.display_name} is not configured yet.[/yellow] "
            f"Eval runs folder: [cyan]{runs_dir}[/cyan]"
        )
        if not Confirm.ask(f"Set up {spec.display_name} (v1) now?", default=True, console=console):
            console.print("Run [bold cyan]uv run nerd-bench setup[/bold cyan] to configure agents.")
            return None
        rec = _create_versioned_run(
            console,
            cfg=cfg,
            runs_dir=runs_dir,
            repo_root=repo_root,
            kind=spec.key,
            display_name=spec.display_name,
            agent_key=spec.key,
        )
        save_config(cfg)
        return rec

    console.print(f"[yellow]No configured agent found for '{agent_query}'.[/yellow]")
    if cfg.agents:
        available = ", ".join(sorted(cfg.agents))
        console.print(f"Configured agents: [cyan]{available}[/cyan]")
    if Confirm.ask(
        f"Create a generic environment for '{agent_query}' (v1) in {runs_dir}?",
        default=False,
        console=console,
    ):
        rec = _create_versioned_run(
            console,
            cfg=cfg,
            runs_dir=runs_dir,
            repo_root=repo_root,
            kind="generic",
            display_name=agent_query,
            agent_key=slugify(agent_query),
        )
        save_config(cfg)
        return rec

    console.print("Run [bold cyan]uv run nerd-bench setup[/bold cyan] to configure agents.")
    return None


def run_benchmark(
    console: Console,
    agent_query: str,
    *,
    fresh: bool = False,
    resume: str | None = None,
    skip_pause: bool = False,
    no_launch: bool = False,
) -> int:
    """Launch a versioned benchmark session for a configured agent."""
    cfg = load_config()
    try:
        record = _resolve_run_for_benchmark(
            console,
            cfg,
            agent_query,
            fresh=fresh,
            resume=resume,
        )
    except Exception as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1

    if not record:
        return 1

    plan = build_launch_plan(record)
    mode_tag = "Resuming" if resume is not None else "Benchmark"
    print_banner(console, f"{mode_tag} · {record.display_name} ({record.run_id})")

    info_table = Table(show_header=False, box=None, padding=(0, 1))
    info_table.add_column("Field", style="bold cyan", width=14)
    info_table.add_column("Value")
    info_table.add_row(
        "Run ID",
        f"[bold white]{record.run_id}[/bold white] "
        f"[dim](nerd-bench {record.benchmark_version} · snapshot {record.snapshot_date})[/dim]",
    )
    info_table.add_row("Agent", f"[bold]{record.display_name}[/bold] [dim]({record.agent})[/dim]")
    info_table.add_row("Workspace", f"[white]{record.workspace_dir}[/white]")
    info_table.add_row("MCP config", f"[dim]{record.mcp_config}[/dim]")
    if plan.argv:
        info_table.add_row("Command", f"[green]{' '.join(plan.argv)}[/green]")
    for k, v in plan.env_overrides.items():
        info_table.add_row(k, f"[dim]{v}[/dim]")

    console.print(Panel(info_table, border_style="cyan", padding=(0, 2)))
    for note in plan.notes:
        console.print(f"  [dim]• {note}[/dim]")

    print_prompts(console)

    if no_launch:
        return 0

    if not plan.argv:
        mcp_path = Path(record.mcp_config)
        if mcp_path.is_file():
            console.print(
                Panel(
                    mcp_path.read_text(encoding="utf-8").strip(),
                    title="[bold]MCP Server JSON (wcapi.json)[/bold]",
                    title_align="left",
                    border_style="dim",
                )
            )
        record.mark_launched()
        save_config(cfg)
        console.print(
            f"[bold green]Ready ({record.run_id}).[/bold green] "
            f"Open [cyan]{record.workspace_dir}[/cyan] in [bold]{record.display_name}[/bold] "
            "and follow the 3 steps above.\n"
        )
        return 0

    env = os.environ.copy()
    env.update(plan.env_overrides)

    if plan.is_gui:
        record.mark_launched()
        save_config(cfg)
        console.print(f"[cyan]Opening {record.display_name} ({record.run_id})…[/cyan]")
        subprocess.Popen(plan.argv, cwd=plan.cwd, env=env)
        return 0

    if not skip_pause and sys.stdin.isatty():
        try:
            Prompt.ask(
                f"[bold cyan]Press Enter to launch {record.display_name} ({record.run_id})[/bold cyan] "
                "[dim](Ctrl+C to cancel)[/dim]",
                default="",
                show_default=False,
                console=console,
            )
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]Launch canceled.[/dim]")
            return 130

    record.mark_launched()
    save_config(cfg)
    try:
        completed = subprocess.run(plan.argv, cwd=plan.cwd, env=env)
        return completed.returncode
    except FileNotFoundError:
        console.print(
            f"[bold red]Could not find executable:[/bold red] {plan.argv[0]}\n"
            f"Install {record.display_name} or open [cyan]{record.workspace_dir}[/cyan] manually."
        )
        return 1
    except KeyboardInterrupt:
        return 130


def run_status(console: Console) -> int:
    """Display versioned run history and detected agents."""
    print_banner(console, "Status & Run History")
    cfg = load_config()
    console.print(f"[bold]Eval runs folder:[/bold] [cyan]{cfg.runs_dir}[/cyan]\n")

    all_runs: list[RunRecord] = [
        run
        for key in sorted(cfg.agents)
        for run in cfg.agents[key].runs
    ]

    if all_runs:
        table = Table(title="Versioned benchmark runs", border_style="cyan", title_justify="left")
        table.add_column("Run ID", style="bold cyan")
        table.add_column("Agent", style="bold white")
        table.add_column("Status")
        table.add_column("Timestamp (UTC)", style="dim")
        table.add_column("Workspace", style="dim")
        for run in all_runs:
            label = run.status_label
            if label == "ready":
                state = "[green]ready[/green]"
            elif label == "launched":
                state = "[cyan]launched[/cyan]"
            else:
                state = "[red]missing[/red]"
            stamp = run.launched_at or run.created_at
            table.add_row(run.run_id, run.display_name, state, stamp, run.workspace_dir)
        console.print(table)
    else:
        console.print(
            "[yellow]No runs configured yet.[/yellow] "
            "Run [bold cyan]uv run nerd-bench setup[/bold cyan] to get started."
        )

    detected = detect_installed_agents()
    console.print()
    if detected:
        names = ", ".join(
            f"[white]{d.spec.display_name}[/white] [dim]({d.spec.key})[/dim]" for d in detected
        )
        console.print(f"[bold]Detected on PATH:[/bold] {names}\n")
    else:
        console.print("[dim]No known coding agents detected on PATH.[/dim]\n")
    return 0


def _resume_menu(console: Console, cfg: BenchConfig) -> int:
    """Let the user choose a specific past run version to reopen."""
    items: list[MenuItem] = []
    for key in sorted(cfg.agents):
        profile = cfg.agents[key]
        for run in reversed(profile.runs):
            stamp = run.launched_at or run.created_at
            items.append(
                MenuItem(
                    value=f"{run.agent}:{run.version_tag}",
                    label=f"{run.run_id}  ({run.display_name})",
                    detail=f"{run.status_label} · {stamp}",
                )
            )
    items.append(MenuItem(value="back", label="Back"))
    choice = single_select(console, "Resume an existing run", items)
    if not choice or choice == "back":
        return 0
    agent_key, version_tag = choice.split(":", 1)
    return run_benchmark(console, agent_key, resume=version_tag)


def run_interactive_home(console: Console) -> int:
    """Interactive launcher when running `uv run nerd-bench` with no arguments."""
    cfg = load_config()
    if not cfg.agents:
        print_banner(console, "Welcome")
        console.print(
            "No eval environments are configured yet.\n"
            "Let's run [bold cyan]setup[/bold cyan] to detect your coding agents and "
            "prepare isolated benchmark runs.\n"
        )
        if Confirm.ask("Start setup now?", default=True, console=console):
            return run_setup(console)
        return 0

    print_banner(console, "Launcher")
    items: list[MenuItem] = []
    has_existing_runs = False
    for key in sorted(cfg.agents):
        profile: AgentProfile = cfg.agents[key]
        latest = profile.latest_run
        if profile.runs:
            has_existing_runs = True
        if latest and latest.is_valid and not latest.is_used:
            detail = f"({key}) · launches {latest.version_tag} (ready)"
        elif latest:
            detail = f"({key}) · auto-creates v{profile.next_version} (latest: {latest.version_tag})"
        else:
            detail = f"({key}) · creates v1"
        items.append(
            MenuItem(
                value=f"bench:{key}",
                label=f"Benchmark {profile.display_name}",
                detail=detail,
            )
        )

    if has_existing_runs:
        items.append(
            MenuItem(
                value="resume",
                label="Resume an existing run…",
                detail="Reopen a previous version without creating a new one",
            )
        )
    items.append(MenuItem(value="status", label="View run history", detail=cfg.runs_dir))
    items.append(MenuItem(value="setup", label="Run setup / add agents", detail=cfg.runs_dir))
    items.append(MenuItem(value="prompts", label="Show benchmark prompts", detail="Copy-paste cheatsheet"))
    items.append(MenuItem(value="quit", label="Quit"))

    choice = single_select(console, "What would you like to do?", items)
    if not choice or choice == "quit":
        return 0
    if choice == "resume":
        return _resume_menu(console, cfg)
    if choice == "status":
        return run_status(console)
    if choice == "setup":
        return run_setup(console)
    if choice == "prompts":
        print_prompts(console)
        return 0
    if choice.startswith("bench:"):
        agent_key = choice.split(":", 1)[1]
        return run_benchmark(console, agent_key)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nerd-bench",
        description="Set up isolated wcapi eval environments and launch versioned coding-agent benchmarks.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"nerd-bench {__version__}",
    )
    parser.add_argument(
        "-b",
        "--benchmark",
        metavar="AGENT",
        help="Launch a benchmark run for an agent (auto-versions v1, v2, v3… on repeat runs).",
    )
    parser.add_argument(
        "--resume",
        nargs="?",
        const="latest",
        default=None,
        metavar="VERSION",
        help="With --benchmark, reopen the latest run or a specific version (e.g. --resume v1).",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="With --benchmark, always create a new versioned run folder before launching.",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="With --benchmark, launch immediately without waiting for Enter.",
    )
    parser.add_argument(
        "--no-launch",
        action="store_true",
        help="With --benchmark, print workspace paths and prompts without starting the agent.",
    )

    subparsers = parser.add_subparsers(dest="command")

    setup_parser = subparsers.add_parser(
        "setup",
        help="Detect installed coding agents and configure eval environments.",
    )
    setup_parser.add_argument(
        "--runs-dir",
        metavar="PATH",
        help="Directory where versioned eval runs will be stored (outside this repo).",
    )

    subparsers.add_parser(
        "status",
        aliases=["runs"],
        help="Show versioned run history and detected agents.",
    )
    subparsers.add_parser("prompts", help="Print the copy-pasteable benchmark prompts.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console()

    if args.benchmark:
        return run_benchmark(
            console,
            args.benchmark,
            fresh=args.fresh,
            resume=args.resume,
            skip_pause=args.yes,
            no_launch=args.no_launch,
        )

    if args.command == "setup":
        return run_setup(console, runs_dir_arg=args.runs_dir)
    if args.command in ("status", "runs"):
        return run_status(console)
    if args.command == "prompts":
        print_prompts(console)
        return 0

    return run_interactive_home(console)


if __name__ == "__main__":
    raise SystemExit(main())
