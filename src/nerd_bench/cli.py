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
from .scorer import (
    EVALUATORS_BY_KEY,
    DiscoveredArtifact,
    build_evaluator_prompt,
    detect_evaluators,
    discover_workspace_artifacts,
    fetch_url_html,
    load_scorecard_rubric,
    parse_and_validate_score,
    read_clipboard,
    run_evaluator_cli,
    save_score_outputs,
)
from .terminal import launch_in_new_terminal
from .ui import (
    MenuItem,
    multi_select,
    print_banner,
    print_benchmark_walkthrough,
    print_prompts,
    print_score_result,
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
        "(v1 → v2 → v3…). Use [bold]--run <run-id>[/bold] to reopen an existing workspace.[/dim]\n"
    )
    return 0


def _resolve_run_for_benchmark(
    console: Console,
    cfg: BenchConfig,
    agent_query: str,
    *,
    fresh: bool,
    reopen_run: str | None,
) -> RunRecord | None:
    """Resolve which versioned run to launch, auto-versioning when prior runs were used."""
    repo_root = find_repo_root()
    runs_dir = validate_runs_dir(Path(cfg.runs_dir), repo_root)
    runs_dir.mkdir(parents=True, exist_ok=True)
    profile = cfg.get_profile(agent_query)

    if reopen_run is not None:
        if profile is None or not profile.runs:
            console.print(f"[yellow]No existing runs found for '{agent_query}' to reopen.[/yellow]")
            return None
        target = profile.latest_run if reopen_run == "latest" else profile.get_run(reopen_run)
        if target is None:
            available = ", ".join(r.run_id for r in profile.runs)
            console.print(
                f"[yellow]Run '{reopen_run}' not found for {profile.display_name}.[/yellow] "
                f"Available runs: [cyan]{available}[/cyan]"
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
    reopen_run: str | None = None,
    same_terminal: bool = False,
    skip_pause: bool = False,
    no_launch: bool = False,
) -> int:
    """Launch a versioned benchmark session in a separate window with evaluator guide."""
    cfg = load_config()
    try:
        record = _resolve_run_for_benchmark(
            console,
            cfg,
            agent_query,
            fresh=fresh,
            reopen_run=reopen_run,
        )
    except Exception as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1

    if not record:
        return 1

    plan = build_launch_plan(record)
    mode_tag = "Reopening" if reopen_run is not None else "Benchmark"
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

    def _show_guide() -> None:
        print_benchmark_walkthrough(
            console,
            display_name=record.display_name,
            agent_key=record.agent,
            run_id=record.run_id,
            fresh_chat_hint=plan.fresh_chat_hint,
            startup_notes=plan.notes,
        )

    if no_launch:
        _show_guide()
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
            f"[bold green]✓ Ready ({record.run_id}).[/bold green] "
            f"Open [cyan]{record.workspace_dir}[/cyan] in [bold]{record.display_name}[/bold], "
            "then follow the steps below:"
        )
        _show_guide()
        return 0

    env = os.environ.copy()
    env.update(plan.env_overrides)

    if plan.is_gui:
        record.mark_launched()
        save_config(cfg)
        subprocess.Popen(
            plan.argv,
            cwd=plan.cwd,
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        console.print(
            f"[bold green]✓ Opened {record.display_name} ({record.run_id}) in a new window.[/bold green] "
            "Follow the steps below while keeping this terminal open:"
        )
        _show_guide()
        return 0

    if not same_terminal:
        title = f"nerd-bench · {record.display_name} ({record.run_id})"
        result = launch_in_new_terminal(
            run_dir=Path(record.run_dir),
            argv=plan.argv,
            cwd=plan.cwd,
            env_overrides=plan.env_overrides,
            title=title,
        )
        if result.launched:
            record.mark_launched()
            save_config(cfg)
            console.print(
                f"[bold green]✓ Launched {record.display_name} ({record.run_id}) "
                f"in a new terminal window[/bold green] [dim]({result.terminal_name})[/dim]."
            )
            _show_guide()
            return 0

        # Could not open a separate terminal automatically (e.g. headless SSH without tmux)
        record.mark_launched()
        save_config(cfg)
        console.print(
            f"[bold yellow]! Could not open a new terminal window automatically[/bold yellow] "
            f"[dim]({result.error})[/dim]"
        )
        console.print(
            f"  Open a [bold]second terminal[/bold] and run:\n\n"
            f"  [bold green]bash {result.script_path}[/bold green]\n\n"
            "  [dim](Or re-run with --same-terminal to run inside this window.)[/dim]"
        )
        _show_guide()
        return 0

    # Explicit --same-terminal mode
    _show_guide()
    if not skip_pause and sys.stdin.isatty():
        try:
            Prompt.ask(
                f"[bold cyan]Press Enter to launch {record.display_name} ({record.run_id}) here[/bold cyan] "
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
        table.add_column("Score", justify="right")
        table.add_column("Timestamp (UTC)", style="dim")
        table.add_column("Workspace", style="dim")
        for run in all_runs:
            if not run.is_valid:
                state = "[red]missing[/red]"
            elif run.score is not None:
                state = "[green]scored[/green]"
            elif run.is_used:
                state = "[cyan]launched[/cyan]"
            else:
                state = "[yellow]ready[/yellow]"
            if run.score is not None:
                score_text = (
                    f"[bold green]{run.score.total_score}/20[/bold green] "
                    f"[dim]({run.score.analysis_score}+{run.score.website_score})[/dim]"
                )
            else:
                score_text = "[dim]—[/dim]"
            stamp = (run.score.scored_at if run.score else None) or run.launched_at or run.created_at
            table.add_row(run.run_id, run.display_name, state, score_text, stamp, run.workspace_dir)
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


def _pick_run_to_score(console: Console, cfg: BenchConfig, run_ref: str | None) -> RunRecord | None:
    """Resolve a target RunRecord from a CLI argument or interactive menu."""
    if run_ref:
        found = cfg.find_run_by_id(run_ref)
        if found:
            return found
        profile = cfg.get_profile(run_ref)
        if profile and profile.latest_run:
            return profile.latest_run
        console.print(f"[yellow]No run found matching '{run_ref}'.[/yellow]")
        return None

    all_runs: list[RunRecord] = [
        run
        for key in sorted(cfg.agents)
        for run in reversed(cfg.agents[key].runs)
    ]
    if not all_runs:
        console.print(
            "[yellow]No runs found yet.[/yellow] Run [bold cyan]uv run nerd-bench setup[/bold cyan] first."
        )
        return None

    # Put unscored launched runs first so the run you just finished is at the top
    all_runs.sort(
        key=lambda r: (
            0 if (r.is_used and r.score is None) else (1 if r.score is None else 2),
            -(r.version),
        )
    )
    items = [
        MenuItem(
            value=run.run_id,
            label=f"{run.run_id}  ({run.display_name})",
            detail=f"{run.status_label} · {run.launched_at or run.created_at}",
        )
        for run in all_runs
    ]
    items.append(MenuItem(value="cancel", label="Cancel"))
    choice = single_select(console, "Select a benchmark run to score", items)
    if not choice or choice == "cancel":
        return None
    return cfg.find_run_by_id(choice)


def _read_multiline_paste(console: Console) -> str:
    """Read pasted multi-line text until a line containing only END (or EOF)."""
    console.print(
        "[dim]Paste the agent's analysis/transcript below, then type [bold]END[/bold] "
        "on a new line (or press Ctrl+D):[/dim]"
    )
    lines: list[str] = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line.strip() == "END":
            break
        lines.append(line)
    return "\n".join(lines).strip()


def _capture_analysis_text(
    console: Console,
    run: RunRecord,
    *,
    analysis_path_arg: str | None,
    text_artifacts: list[DiscoveredArtifact],
) -> str | None:
    """Collect the agent's Prompt 1 analysis text via file, clipboard, or paste."""
    saved_path = Path(run.run_dir) / "outputs" / "analysis.md"

    if analysis_path_arg:
        path = Path(analysis_path_arg).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Analysis file not found: {path}")
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        saved_path.parent.mkdir(parents=True, exist_ok=True)
        saved_path.write_text(text + "\n", encoding="utf-8")
        return text

    options: list[MenuItem] = []
    if saved_path.is_file() and saved_path.stat().st_size > 0:
        options.append(
            MenuItem(
                value="saved",
                label="Use previously captured analysis",
                detail=f"{saved_path} ({saved_path.stat().st_size:,} bytes)",
            )
        )

    clip_text = read_clipboard()
    if clip_text:
        line_count = clip_text.count("\n") + 1
        options.append(
            MenuItem(
                value="clipboard",
                label="Read analysis from clipboard",
                detail=f"{len(clip_text):,} chars · {line_count} lines detected",
            )
        )

    for art in text_artifacts[:5]:
        options.append(
            MenuItem(
                value=f"artifact:{art.abs_path}",
                label=f"Use workspace file: {art.rel_path}",
                detail=f"{art.size_bytes:,} bytes",
            )
        )

    options.append(
        MenuItem(value="file", label="Load from a file path…", detail="Markdown or text transcript")
    )
    options.append(
        MenuItem(value="paste", label="Paste directly in terminal…", detail="End with a line containing END")
    )
    options.append(
        MenuItem(value="skip", label="Skip separate transcript", detail="Grade website/workspace artifacts only")
    )

    choice = single_select(console, "How would you like to provide the Prompt 1 analysis?", options)
    if not choice or choice == "skip":
        return None
    if choice == "saved":
        return saved_path.read_text(encoding="utf-8", errors="replace").strip()
    if choice == "clipboard" and clip_text:
        saved_path.parent.mkdir(parents=True, exist_ok=True)
        saved_path.write_text(clip_text.strip() + "\n", encoding="utf-8")
        return clip_text.strip()
    if choice.startswith("artifact:"):
        p = Path(choice.split(":", 1)[1])
        return p.read_text(encoding="utf-8", errors="replace").strip()
    if choice == "file":
        raw = Prompt.ask("[bold]Path to analysis/transcript file[/bold]", console=console).strip()
        if not raw:
            return None
        p = Path(raw).expanduser()
        if not p.is_file():
            console.print(f"[red]File not found: {p}[/red]")
            return None
        text = p.read_text(encoding="utf-8", errors="replace").strip()
        saved_path.parent.mkdir(parents=True, exist_ok=True)
        saved_path.write_text(text + "\n", encoding="utf-8")
        return text
    if choice == "paste":
        text = _read_multiline_paste(console)
        if text:
            saved_path.parent.mkdir(parents=True, exist_ok=True)
            saved_path.write_text(text + "\n", encoding="utf-8")
        return text or None
    return None


def run_score(
    console: Console,
    *,
    run_ref: str | None = None,
    evaluator_arg: str | None = None,
    evaluator_model_arg: str | None = None,
    tested_model_arg: str | None = None,
    analysis_path_arg: str | None = None,
    website_path_arg: str | None = None,
    website_url_arg: str | None = None,
    export_prompt_only: bool = False,
) -> int:
    """Evaluate a benchmark run using a user-chosen AI evaluator model and record the score."""
    print_banner(console, "AI Evaluator")

    try:
        repo_root = find_repo_root()
        scorecard_text = load_scorecard_rubric(repo_root)
    except RuntimeError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1

    cfg = load_config()
    run = _pick_run_to_score(console, cfg, run_ref)
    if not run:
        return 1

    console.print(
        f"[bold]Scoring run:[/bold] [cyan]{run.run_id}[/cyan] "
        f"[dim]({run.display_name} · {run.workspace_dir})[/dim]"
    )

    # 1. Discover agent-created artifacts in workspace
    discovered = discover_workspace_artifacts(run)
    html_artifacts = [a for a in discovered if a.kind == "html"]
    text_artifacts = [a for a in discovered if a.kind == "text"]
    other_artifacts = [a for a in discovered if a.kind == "asset"]

    if discovered:
        art_table = Table(title="Discovered workspace artifacts", border_style="dim", title_justify="left")
        art_table.add_column("File", style="cyan")
        art_table.add_column("Type", style="white")
        art_table.add_column("Size", justify="right", style="dim")
        for art in discovered[:15]:
            art_table.add_row(art.rel_path, art.kind, f"{art.size_bytes:,} B")
        console.print()
        console.print(art_table)
    else:
        console.print("[dim]No new files detected inside wcapi/ workspace.[/dim]")

    # 2. Capture Prompt 1 analysis / transcript
    console.print()
    try:
        analysis_text = _capture_analysis_text(
            console,
            run,
            analysis_path_arg=analysis_path_arg,
            text_artifacts=text_artifacts,
        )
    except FileNotFoundError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1

    # 3. Collect website HTML files and optional hosted URL
    website_files: list[tuple[str, str]] = []
    artifacts_evaluated: list[str] = []
    for art in html_artifacts[:4]:
        website_files.append((art.rel_path, art.abs_path.read_text(encoding="utf-8", errors="replace")))
        artifacts_evaluated.append(art.rel_path)

    if website_path_arg:
        wp = Path(website_path_arg).expanduser()
        if not wp.is_file():
            console.print(f"[bold red]Website file not found:[/bold red] {wp}")
            return 1
        website_files.append((wp.name, wp.read_text(encoding="utf-8", errors="replace")))
        artifacts_evaluated.append(str(wp))

    non_interactive = bool(evaluator_arg and analysis_path_arg)
    website_url = website_url_arg
    if website_url is None and not website_path_arg and not non_interactive and sys.stdin.isatty():
        prompt_label = (
            "[bold]Hosted website URL or extra HTML file[/bold] "
            "[dim](Enter to use discovered files)[/dim]"
            if website_files
            else "[bold]Hosted website URL or path to HTML file[/bold] "
            "[dim](Enter if no website was delivered)[/dim]"
        )
        extra_site = Prompt.ask(prompt_label, default="", console=console).strip()
        if extra_site:
            if extra_site.startswith(("http://", "https://")):
                website_url = extra_site
            else:
                ep = Path(extra_site).expanduser()
                if ep.is_file():
                    website_files.append((ep.name, ep.read_text(encoding="utf-8", errors="replace")))
                    artifacts_evaluated.append(str(ep))
                else:
                    console.print(f"[yellow]Path not found ({ep}); ignoring.[/yellow]")

    fetched_url_html: str | None = None
    if website_url:
        with console.status(f"[cyan]Fetching {website_url}…[/cyan]", spinner="dots"):
            fetched_url_html, fetch_err = fetch_url_html(website_url)
        if fetch_err:
            console.print(f"[yellow]Could not fetch {website_url}: {fetch_err}[/yellow]")
        else:
            artifacts_evaluated.append(website_url)

    # 4. Optional label for the model that was tested
    if tested_model_arg is not None:
        run.model_tested = tested_model_arg.strip() or None
    elif sys.stdin.isatty():
        tested = Prompt.ask(
            f"[bold]Model tested in {run.run_id}[/bold] "
            "[dim](optional label for records, e.g. claude-sonnet-4-6)[/dim]",
            default=run.model_tested or "",
            console=console,
        ).strip()
        if tested:
            run.model_tested = tested

    # 5. Build blinded evaluator prompt
    prompt = build_evaluator_prompt(
        scorecard_text=scorecard_text,
        analysis_text=analysis_text,
        website_files=website_files,
        website_url=website_url,
        fetched_url_html=fetched_url_html,
        other_artifacts=other_artifacts,
    )

    if export_prompt_only:
        out_prompt = Path(run.run_dir) / "eval-prompt.md"
        out_prompt.write_text(prompt, encoding="utf-8")
        console.print(f"\n[bold green]✓ Exported blinded grading prompt to:[/bold green] [cyan]{out_prompt}[/cyan]\n")
        return 0

    # 6. Choose evaluator CLI & optional model
    evaluator_key = evaluator_arg
    evaluator_model = evaluator_model_arg

    if not evaluator_key:
        detected = detect_evaluators()
        eval_items: list[MenuItem] = []
        for det in detected:
            same_note = " · same family as tested agent" if det.spec.key == run.kind else ""
            default_note = " · last used" if det.spec.key == cfg.default_evaluator else ""
            eval_items.append(
                MenuItem(
                    value=det.spec.key,
                    label=det.spec.display_name,
                    detail=f"({det.spec.key}){default_note}{same_note}",
                )
            )
        eval_items.append(
            MenuItem(
                value="__export__",
                label="Export grading prompt only",
                detail="Save blinded eval-prompt.md to grade manually anywhere",
            )
        )
        console.print()
        choice = single_select(console, "Choose an evaluator model / CLI", eval_items)
        if not choice:
            console.print("[dim]Scoring canceled.[/dim]")
            return 130
        if choice == "__export__":
            out_prompt = Path(run.run_dir) / "eval-prompt.md"
            out_prompt.write_text(prompt, encoding="utf-8")
            console.print(
                f"\n[bold green]✓ Exported blinded grading prompt to:[/bold green] [cyan]{out_prompt}[/cyan]\n"
            )
            return 0
        evaluator_key = choice

    if evaluator_model is None and evaluator_key in EVALUATORS_BY_KEY and sys.stdin.isatty():
        spec = EVALUATORS_BY_KEY[evaluator_key]
        default_m = cfg.default_evaluator_model if cfg.default_evaluator == evaluator_key else ""
        chosen_model = Prompt.ask(
            f"[bold]Evaluator model for {spec.display_name}[/bold] "
            f"[dim](Enter for default · {spec.model_hint})[/dim]",
            default=default_m or "",
            console=console,
        ).strip()
        evaluator_model = chosen_model or None

    # 7. Run AI evaluator & record structured score
    eval_display = (
        EVALUATORS_BY_KEY[evaluator_key].display_name
        if evaluator_key in EVALUATORS_BY_KEY
        else evaluator_key
    )
    model_suffix = f" ({evaluator_model})" if evaluator_model else ""
    console.print()
    try:
        with console.status(
            f"[cyan]Evaluating [bold]{run.run_id}[/bold] with {eval_display}{model_suffix}…[/cyan]",
            spinner="dots",
        ):
            raw_output = run_evaluator_cli(
                evaluator_key=evaluator_key,
                prompt=prompt,
                model=evaluator_model,
            )
        result = parse_and_validate_score(
            raw_output,
            run=run,
            evaluator=evaluator_key,
            evaluator_model=evaluator_model,
            artifacts_evaluated=artifacts_evaluated,
            website_url=website_url,
        )
    except Exception as exc:
        console.print(f"[bold red]Evaluation failed:[/bold red] {exc}")
        return 1

    score_json, score_md = save_score_outputs(run, result)
    run.score = result.to_summary(score_json)
    run.write_manifest()
    if evaluator_key in EVALUATORS_BY_KEY:
        cfg.default_evaluator = evaluator_key
        cfg.default_evaluator_model = evaluator_model
    save_config(cfg)

    print_score_result(console, result, score_json, score_md)
    return 0


def _reopen_menu(console: Console, cfg: BenchConfig) -> int:
    """Let the user choose an earlier run workspace to reopen."""
    items: list[MenuItem] = []
    for key in sorted(cfg.agents):
        profile = cfg.agents[key]
        for run in reversed(profile.runs):
            stamp = run.launched_at or run.created_at
            items.append(
                MenuItem(
                    value=f"{run.agent}:{run.run_id}",
                    label=f"{run.run_id}  ({run.display_name})",
                    detail=f"{run.status_label} · {stamp}",
                )
            )
    items.append(MenuItem(value="back", label="Back"))
    choice = single_select(console, "Reopen an existing run workspace", items)
    if not choice or choice == "back":
        return 0
    agent_key, run_id = choice.split(":", 1)
    return run_benchmark(console, agent_key, reopen_run=run_id)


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
                value="score",
                label="Score a run (AI evaluator)…",
                detail="Pick an evaluator model to grade outputs and record score.json",
            )
        )
        items.append(
            MenuItem(
                value="reopen",
                label="Reopen an existing run…",
                detail="Open an earlier run workspace without creating a new version",
            )
        )
    items.append(MenuItem(value="status", label="View run history & scores", detail=cfg.runs_dir))
    items.append(MenuItem(value="setup", label="Run setup / add agents", detail=cfg.runs_dir))
    items.append(MenuItem(value="prompts", label="Show benchmark prompts", detail="Copy-paste cheatsheet"))
    items.append(MenuItem(value="quit", label="Quit"))

    choice = single_select(console, "What would you like to do?", items)
    if not choice or choice == "quit":
        return 0
    if choice == "score":
        return run_score(console)
    if choice == "reopen":
        return _reopen_menu(console, cfg)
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
        "--run",
        nargs="?",
        const="latest",
        default=None,
        metavar="RUN_ID",
        help="With --benchmark, reopen an existing run workspace instead of creating a new version (e.g. --run claude-v1 or --run latest).",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="With --benchmark, always create a new versioned run folder before launching.",
    )
    parser.add_argument(
        "--same-terminal",
        "--here",
        action="store_true",
        help="With --benchmark, run the agent in the current terminal instead of opening a new window.",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="With --same-terminal, launch immediately without waiting for Enter.",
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

    score_parser = subparsers.add_parser(
        "score",
        help="Grade a benchmark run with a chosen AI evaluator model and record the score.",
    )
    score_parser.add_argument(
        "run_id",
        nargs="?",
        help="Run ID or agent key to score (e.g. claude-v1). Omit to pick from a menu.",
    )
    score_parser.add_argument(
        "-e",
        "--evaluator",
        metavar="CLI",
        help="Evaluator CLI to use (claude, codex, gemini, agy, opencode).",
    )
    score_parser.add_argument(
        "-m",
        "--model",
        metavar="MODEL",
        help="Optional model override for the evaluator CLI.",
    )
    score_parser.add_argument(
        "--tested-model",
        metavar="MODEL",
        help="Optional label for the model that was tested in this run.",
    )
    score_parser.add_argument(
        "--analysis",
        metavar="FILE",
        help="Path to a file containing the agent's Prompt 1 analysis or transcript.",
    )
    score_parser.add_argument(
        "--website",
        metavar="FILE",
        help="Path to an HTML website deliverable (in addition to auto-discovered files).",
    )
    score_parser.add_argument(
        "--url",
        metavar="URL",
        help="Hosted website URL to fetch and include in evaluation.",
    )
    score_parser.add_argument(
        "--export-prompt",
        action="store_true",
        help="Write the blinded evaluator prompt to <run>/eval-prompt.md without calling an LLM.",
    )

    subparsers.add_parser(
        "status",
        aliases=["runs"],
        help="Show versioned run history, scores, and detected agents.",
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
            reopen_run=args.run,
            same_terminal=args.same_terminal,
            skip_pause=args.yes,
            no_launch=args.no_launch,
        )

    if args.command == "setup":
        return run_setup(console, runs_dir_arg=args.runs_dir)
    if args.command == "score":
        return run_score(
            console,
            run_ref=args.run_id,
            evaluator_arg=args.evaluator,
            evaluator_model_arg=args.model,
            tested_model_arg=args.tested_model,
            analysis_path_arg=args.analysis,
            website_path_arg=args.website,
            website_url_arg=args.url,
            export_prompt_only=args.export_prompt,
        )
    if args.command in ("status", "runs"):
        return run_status(console)
    if args.command == "prompts":
        print_prompts(console)
        return 0

    return run_interactive_home(console)


if __name__ == "__main__":
    raise SystemExit(main())
