"""Command-line interface for nerd-bench setup and versioned benchmark launches."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys

from rich.cells import cell_len
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table
from rich.text import Text

from . import __version__
from .agents import (
    DetectedAgent,
    LaunchPlan,
    build_launch_plan,
    configure_agent_environment,
    detect_installed_agents,
    resolve_known_spec,
)
from .config import (
    AgentProfile,
    exclusive,
    config_path,
    BenchConfig,
    RunRecord,
    load_config,
    next_versioned_run_dir,
    save_config,
    slugify,
)
from .env import find_repo_root, prepare_run, validate_runs_dir, verify_run
from .models import discover_models, supports_model_flag
from .scorer import (
    EVALUATORS_BY_KEY,
    DiscoveredArtifact,
    build_evaluator_prompt,
    detect_evaluators,
    discover_workspace_artifacts,
    review_websites,
    load_scorecard_rubric,
    parse_and_validate_score,
    read_clipboard,
    run_evaluator_cli,
    save_score_outputs,
)
from .recordings import find_recording
from .terminal import launch_in_new_terminal
from .tmux_cockpit import (
    attach_cockpit_session,
    ensure_tmux_conf,
    kill_cockpit_session,
    list_sessions_command,
    session_exists,
    start_cockpit_session,
    tmux_executable,
)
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
    model: str | None = None,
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
            model=model,
            custom_launch_command=custom_launch_command,
        )

    cfg.register_run(record)
    model_note = f" [dim](model: {record.model_tested})[/dim]" if record.model_tested else ""
    console.print(
        f"  [bold green]✓[/bold green] [bold]{display_name}[/bold] "
        f"[cyan]{record.version_tag}[/cyan]{model_note} → [cyan]{dest}[/cyan]"
    )
    console.print(f"    [dim]{verify_msg}[/dim]")
    for note in notes:
        console.print(f"    [dim]{note}[/dim]")
    return record


def _pick_model(
    console: Console,
    *,
    agent_key: str,
    display_name: str,
    current_model: str | None = None,
    title: str | None = None,
) -> str | None:
    """Discover available models for a CLI and let the user pick one (or CLI default)."""
    with console.status(f"[cyan]Discovering available models for {display_name}…[/cyan]", spinner="dots"):
        options = discover_models(agent_key, current_model=current_model)

    items: list[MenuItem] = [
        MenuItem(
            value="__default__",
            label="CLI default",
            detail=f"Use {display_name}'s built-in default model (no model flag)",
        )
    ]
    for opt in options:
        items.append(MenuItem(value=opt.id, label=opt.label, detail=opt.source))
    items.append(
        MenuItem(
            value="__custom__",
            label="Enter a custom model name…",
            detail="Type any model ID accepted by this CLI",
        )
    )

    menu_title = title or f"Choose default model for {display_name}"
    choice = single_select(console, menu_title, items)
    if not choice or choice == "__default__":
        return None
    if choice == "__custom__":
        entered = Prompt.ask(
            f"[bold]Model name for {display_name}[/bold] [dim](blank for CLI default)[/dim]",
            default=current_model or "",
            console=console,
        ).strip()
        return entered or None
    return choice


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


def _prompt_evaluator_setup(
    console: Console,
    cfg: BenchConfig,
    *,
    evaluator_arg: str | None = None,
    evaluator_model_arg: str | None = None,
) -> None:
    """Configure one consistent AI evaluator agent & optional model during setup."""
    if evaluator_arg:
        cfg.default_evaluator = evaluator_arg.strip()
        if evaluator_model_arg is not None:
            cfg.default_evaluator_model = evaluator_model_arg.strip() or None
        return

    detected = detect_evaluators()
    if not detected:
        console.print(
            "\n[dim]No supported headless evaluator CLIs detected on PATH "
            "(claude, codex, gemini, agy, opencode). You can still export prompts when scoring.[/dim]"
        )
        return

    console.print()
    eval_items: list[MenuItem] = []
    # Put previously configured evaluator first if still installed
    ordered = sorted(
        detected,
        key=lambda d: (0 if d.spec.key == cfg.default_evaluator else 1, d.spec.key),
    )
    for det in ordered:
        current_note = " · current default" if det.spec.key == cfg.default_evaluator else ""
        eval_items.append(
            MenuItem(
                value=det.spec.key,
                label=det.spec.display_name,
                detail=f"({det.spec.key}){current_note} · used consistently across all runs",
            )
        )
    eval_items.append(
        MenuItem(
            value="__skip__",
            label="Skip for now",
            detail="Choose an evaluator later when running 'uv run nerd-bench score'",
        )
    )

    choice = single_select(
        console,
        "Choose one consistent AI evaluator for scoring all runs",
        eval_items,
    )
    if not choice or choice == "__skip__":
        return

    cfg.default_evaluator = choice
    if evaluator_model_arg is not None:
        cfg.default_evaluator_model = evaluator_model_arg.strip() or None
    elif choice in EVALUATORS_BY_KEY:
        spec = EVALUATORS_BY_KEY[choice]
        cfg.default_evaluator_model = _pick_model(
            console,
            agent_key=choice,
            display_name=spec.display_name,
            current_model=cfg.default_evaluator_model,
            title=f"Pin model for AI evaluator ({spec.display_name})",
        )


def run_setup(
    console: Console,
    runs_dir_arg: str | None = None,
    evaluator_arg: str | None = None,
    evaluator_model_arg: str | None = None,
) -> int:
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

    # Pick default models for each selected CLI agent before building runs
    selected_models: dict[str, str | None] = {}
    detected_by_key = {item.spec.key: item for item in detected}
    for key in chosen_known:
        spec = detected_by_key[key].spec
        existing_profile = cfg.agents.get(spec.key)
        current_m = existing_profile.default_model if existing_profile else None
        if supports_model_flag(spec.key):
            console.print()
            selected_models[spec.key] = _pick_model(
                console,
                agent_key=spec.key,
                display_name=spec.display_name,
                current_model=current_m,
            )
        else:
            selected_models[spec.key] = current_m

    console.print()
    console.print("[bold]Building versioned eval environments…[/bold]")
    configured: list[RunRecord] = []

    for key in chosen_known:
        spec = detected_by_key[key].spec
        chosen_model = selected_models.get(spec.key)
        try:
            rec = _create_versioned_run(
                console,
                cfg=cfg,
                runs_dir=runs_dir,
                repo_root=repo_root,
                kind=spec.key,
                display_name=spec.display_name,
                agent_key=spec.key,
                model=chosen_model,
            )
            profile = cfg.agents.get(spec.key)
            if profile is not None:
                profile.default_model = chosen_model
            configured.append(rec)
        except Exception as exc:
            console.print(f"  [bold red]✗[/bold red] [bold]{spec.display_name}[/bold]: {exc}")

    for name, launch_cmd in custom_agents:
        known = resolve_known_spec(name)
        kind = known.key if known else "generic"
        agent_key = known.key if known else slugify(name)
        display = known.display_name if known else name
        chosen_model: str | None = None
        if supports_model_flag(kind):
            existing_profile = cfg.agents.get(agent_key)
            chosen_model = _pick_model(
                console,
                agent_key=kind,
                display_name=display,
                current_model=existing_profile.default_model if existing_profile else None,
            )
        try:
            rec = _create_versioned_run(
                console,
                cfg=cfg,
                runs_dir=runs_dir,
                repo_root=repo_root,
                kind=kind,
                display_name=display,
                agent_key=agent_key,
                model=chosen_model,
                custom_launch_command=launch_cmd,
            )
            profile = cfg.agents.get(agent_key)
            if profile is not None:
                profile.default_model = chosen_model
            configured.append(rec)
        except Exception as exc:
            console.print(f"  [bold red]✗[/bold red] [bold]{display}[/bold]: {exc}")

    _prompt_evaluator_setup(
        console,
        cfg,
        evaluator_arg=evaluator_arg,
        evaluator_model_arg=evaluator_model_arg,
    )

    saved_path = save_config(cfg)
    console.print()

    if not configured:
        console.print("[bold red]No environments were created.[/bold red]")
        return 1

    summary = Table(title="Ready to benchmark", border_style="green", title_justify="left")
    summary.add_column("Run ID", style="bold cyan")
    summary.add_column("Agent", style="bold white")
    summary.add_column("Model", style="magenta")
    summary.add_column("Launch command", style="green")
    summary.add_column("Workspace", style="dim")
    for rec in configured:
        summary.add_row(
            rec.run_id,
            rec.display_name,
            rec.model_tested or "[dim]CLI default[/dim]",
            f"uv run nerd-bench --benchmark {rec.agent}",
            rec.workspace_dir,
        )
    console.print(summary)
    if cfg.default_evaluator:
        eval_name = (
            EVALUATORS_BY_KEY[cfg.default_evaluator].display_name
            if cfg.default_evaluator in EVALUATORS_BY_KEY
            else cfg.default_evaluator
        )
        model_tag = f" ({cfg.default_evaluator_model})" if cfg.default_evaluator_model else ""
        console.print(
            f"[bold]Consistent AI evaluator:[/bold] [green]{eval_name}{model_tag}[/green] "
            "[dim](used automatically by 'uv run nerd-bench score')[/dim]"
        )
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
    model_override: str | None = None,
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
        if model_override:
            target.model_tested = model_override
            target.write_manifest()
            save_config(cfg)
        return target

    if profile is not None:
        effective_model = model_override if model_override is not None else profile.default_model
        latest = profile.latest_run
        if latest and latest.is_valid and not latest.is_used and not fresh:
            if model_override and latest.model_tested != model_override:
                latest.model_tested = model_override
                latest.write_manifest()
                save_config(cfg)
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
            model=effective_model,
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
            model=model_override,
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
            model=model_override,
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
    model_override: str | None = None,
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
            model_override=model_override,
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
    if record.model_tested:
        info_table.add_row("Model", f"[magenta]{record.model_tested}[/magenta]")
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


def _short_timestamp(iso_utc: str, *, include_year: bool = False) -> str:
    """Format an ISO UTC timestamp compactly for narrow terminal tables."""
    if not iso_utc:
        return "—"
    # Input: 2026-12-20T02:10:44Z
    cleaned = iso_utc.replace("T", " ").rstrip("Z")
    if len(cleaned) >= 16:
        return f"{cleaned[:16]}Z" if include_year else f"{cleaned[5:16]}Z"
    return iso_utc


def _relative_run_path(workspace_dir: str, runs_dir: str) -> str:
    """Show a short path relative to runs_dir when possible."""
    try:
        rel = Path(workspace_dir).resolve().relative_to(Path(runs_dir).expanduser().resolve())
        return rel.as_posix()
    except ValueError:
        return workspace_dir


def run_status(console: Console) -> int:
    """Display versioned run history and detected agents."""
    print_banner(console, "Status & Run History")
    cfg = load_config()
    console.print(f"[bold]Eval runs folder:[/bold] [cyan]{cfg.runs_dir}[/cyan]")
    if cfg.default_evaluator:
        eval_name = (
            EVALUATORS_BY_KEY[cfg.default_evaluator].display_name
            if cfg.default_evaluator in EVALUATORS_BY_KEY
            else cfg.default_evaluator
        )
        model_tag = f" ({cfg.default_evaluator_model})" if cfg.default_evaluator_model else ""
        console.print(f"[bold]AI evaluator:[/bold]     [green]{eval_name}{model_tag}[/green]")
    else:
        console.print(
            "[bold]AI evaluator:[/bold]     [dim]not set (configure via 'uv run nerd-bench setup')[/dim]"
        )
    console.print()

    all_runs: list[RunRecord] = [
        run
        for key in sorted(cfg.agents)
        for run in cfg.agents[key].runs
    ]

    if all_runs:
        width = console.width
        title = "Versioned benchmark runs"
        # Four columns need 13 cells of borders/padding, plus status and score.
        run_width = max(cell_len(run.run_id) for run in all_runs)
        model_width = max(cell_len(run.model_tested or "default") for run in all_runs)
        # Let unusually long model names wrap instead of forcing a list on wide panes.
        compact_width = 13 + run_width + min(model_width, 30) + len("launched") + len("20/20")
        stacked = width < 95 and width < compact_width
        table = Table(title=title, border_style="cyan", title_justify="left")
        if stacked:
            console.print(title, style="italic")
        else:
            table.add_column("Run ID" if width >= 95 else "Run", style="bold cyan", no_wrap=True)
            if width >= 95:
                table.add_column("Agent", style="bold white", no_wrap=True)
            table.add_column("Model", style="magenta", overflow="fold")
            table.add_column("Status", no_wrap=True)
            table.add_column("Score", justify="right", no_wrap=True)
            if width >= 95:
                table.add_column("Updated (UTC)" if width >= 130 else "Updated", style="dim", no_wrap=True)
            if width >= 130:
                table.add_column("Folder", style="dim", overflow="ellipsis")

        for run in all_runs:
            if not run.is_valid:
                state = "[red]missing[/red]"
            elif run.score is not None:
                state = "[green]scored[/green]"
            else:
                state = Text(run.status_label, style="cyan" if run.is_used else "yellow")

            score_text = "[dim]—[/dim]"
            if run.score is not None:
                score_text = f"[bold green]{run.score.total_score}/20[/bold green]"
                if width >= 95:
                    score_text += f" [dim]({run.score.analysis_score}+{run.score.website_score})[/dim]"

            model = Text(run.model_tested or "default", style="magenta" if run.model_tested else "dim")
            if stacked:
                console.print(Text(run.run_id, style="bold cyan"), state, score_text, sep="  ")
                console.print("  Model", model)
                continue

            row: list[str | Text] = [run.run_id]
            if width >= 95:
                row.append(run.display_name)
            row.extend([model, state, score_text])
            if width >= 95:
                stamp = (run.score.scored_at if run.score else None) or run.launched_at or run.created_at
                row.append(_short_timestamp(stamp, include_year=width >= 130))
            if width >= 130:
                row.append(_relative_run_path(run.workspace_dir, cfg.runs_dir))
            table.add_row(*row)
        if not stacked:
            console.print(table)
        for run in all_runs:
            if run.status_label in ("attention", "blocked"):
                console.print(Text(f"{run.run_id} · {run.extra['auto']['reason']}"))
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
    if not choice:
        raise KeyboardInterrupt
    if choice == "skip":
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

    try:
        with exclusive(Path(run.run_dir) / ".score.lock"):
            cfg = load_config()
            run = cfg.find_run_by_id(run.run_id)
            if not run:
                raise RuntimeError("Run was removed.")
            if "auto" in run.extra:
                raise RuntimeError(f"Managed run. Use nerd-bench auto-score {run.run_id} to resume or view its score.")
            return _score_manual(console, cfg, run, scorecard_text, evaluator_arg, evaluator_model_arg,
                                 tested_model_arg, analysis_path_arg, website_path_arg,
                                 website_url_arg, export_prompt_only)
    except (RuntimeError, OSError, ValueError) as exc:
        console.print(str(exc), style="red", markup=False)
        return 1


def _score_manual(
    console: Console, cfg: BenchConfig, run: RunRecord, scorecard_text: str,
    evaluator_arg: str | None, evaluator_model_arg: str | None, tested_model_arg: str | None,
    analysis_path_arg: str | None, website_path_arg: str | None, website_url_arg: str | None,
    export_prompt_only: bool,
) -> int:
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
        recording = find_recording(run)
        outputs = Path(run.run_dir) / "outputs"
        workspace_answer = Path(run.workspace_dir) / "analysis.md"
        if analysis_path_arg is None and recording:
            analysis_text = recording.analysis
            outputs.mkdir(exist_ok=True)
            (outputs / "analysis.md").write_text(analysis_text, encoding="utf-8")
            if workspace_answer.is_file() and not workspace_answer.is_symlink():
                submitted = workspace_answer.read_text(encoding="utf-8", errors="replace").strip()
                if submitted and submitted != analysis_text.strip():
                    analysis_text += "\n\nWorkspace analysis.md (collected after delivery):\n" + submitted
            console.print(f"Recovered Prompt 1 from session ({len(analysis_text):,} characters, "
                          f"{len(recording.tools)} wcapi calls).")
        else:
            if not analysis_path_arg:
                for candidate in (outputs / "analysis.md", workspace_answer):
                    if candidate.is_file() and not candidate.is_symlink() and candidate.stat().st_size:
                        analysis_path_arg = str(candidate)
                        break
            if not analysis_path_arg and not sys.stdin.isatty():
                raise RuntimeError("No completed Prompt 1 found. Supply --analysis FILE.")
            analysis_text = _capture_analysis_text(
                console, run, analysis_path_arg=analysis_path_arg, text_artifacts=text_artifacts,
            )
    except KeyboardInterrupt:
        console.print("[dim]Scoring canceled.[/dim]")
        return 130
    except FileNotFoundError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1

    # 3. Collect website HTML files and optional hosted URL
    website_files: list[tuple[str, str]] = []
    artifacts_evaluated: list[str] = []
    website_url = website_url_arg
    interactive = sys.stdin.isatty() and not (evaluator_arg and analysis_path_arg)
    if not website_path_arg and not website_url:
        if recording and recording.artifact and interactive:
            source = recording.artifact
            console.print(Text(f"Recorded artifact source: {source}"))
            if source.suffix.lower() in (".html", ".htm") and source.is_file() and not source.is_symlink():
                if Confirm.ask("Review this local copy? Hosted access remains unverified", console=console):
                    website_path_arg = str(source)
        if not website_path_arg and interactive and not any(a.rel_path == "website.html" for a in html_artifacts):
            extra = Prompt.ask("Website URL or HTML path (Enter for discovered files)",
                               default="", console=console).strip()
            if extra.startswith(("http://", "https://")):
                website_url = extra
            elif extra:
                website_path_arg = extra

    if website_path_arg:
        path = Path(website_path_arg).expanduser()
        website_files.append((path.name, path.read_text(encoding="utf-8", errors="replace")))
        artifacts_evaluated.append(str(path))
    elif not website_url:
        targets = [a for a in html_artifacts if a.rel_path == "website.html"] or html_artifacts[:4]
        for art in targets:
            source_text = art.abs_path.read_text(encoding="utf-8", errors="replace")
            if any(source_text == html for _, html in website_files):
                continue
            website_files.append((art.rel_path, source_text))
            artifacts_evaluated.append(art.rel_path)
    if website_url:
        if not website_url.startswith(("http://", "https://")):
            raise ValueError("Website URL must use HTTP or HTTPS.")
        artifacts_evaluated.append(website_url)
    if not website_files and not website_url and recording and recording.artifact:
        raise RuntimeError("Recorded artifact unavailable. Supply --website FILE or --url URL.")
    with console.status("Checking desktop and phone layouts…"):
        reviews, images = review_websites(run, website_files, website_url)
    if website_url and not website_files:
        for view in reviews[0]["viewports"].values():
            text = " ".join(f.get("text", "") for f in view["frames"])
            login = any(word in text.lower() for word in ("sign in", "log in", "access denied", "request access"))
            if len(text.strip()) < 100 or (view["http_status"] or 0) >= 400 or (login and len(text) < 1000):
                raise RuntimeError("Hosted content unverified. Inspect outputs/viewer-0 or use --website FILE.")
    non_interactive = not interactive

    # 4. Optional label for the model that was tested (skip prompt if already pinned at setup/launch)
    if tested_model_arg is not None:
        run.model_tested = tested_model_arg.strip() or None
    elif not run.model_tested and not non_interactive and sys.stdin.isatty():
        tested = Prompt.ask(
            f"[bold]Model tested in {run.run_id}[/bold] "
            "[dim](optional label for records, e.g. claude-sonnet-4-6)[/dim]",
            default="",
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
        fetched_url_html=None,
        tools=recording.tools if recording else None,
        delivery=recording.delivery if recording else "",
        reviews=reviews,
        other_artifacts=other_artifacts,
    )

    if export_prompt_only:
        out_prompt = Path(run.run_dir) / "eval-prompt.md"
        out_prompt.write_text(prompt, encoding="utf-8")
        console.print(f"\n[bold green]✓ Exported blinded grading prompt to:[/bold green] [cyan]{out_prompt}[/cyan]\n")
        return 0

    # 6. Resolve evaluator CLI & optional model (use locked setup evaluator by default)
    evaluator_key = evaluator_arg
    evaluator_model = evaluator_model_arg
    used_setup_default = False

    if not evaluator_key and cfg.default_evaluator:
        evaluator_key = cfg.default_evaluator
        if evaluator_model is None:
            evaluator_model = cfg.default_evaluator_model
        used_setup_default = True
        eval_name = (
            EVALUATORS_BY_KEY[evaluator_key].display_name
            if evaluator_key in EVALUATORS_BY_KEY
            else evaluator_key
        )
        m_tag = f" ({evaluator_model})" if evaluator_model else ""
        console.print(
            f"\n[bold]Using configured evaluator:[/bold] [green]{eval_name}{m_tag}[/green] "
            "[dim](override with --evaluator or change via 'uv run nerd-bench setup')[/dim]"
        )
    elif not evaluator_key:
        detected = detect_evaluators()
        eval_items: list[MenuItem] = []
        for det in detected:
            same_note = " · same family as tested agent" if det.spec.key == run.kind else ""
            eval_items.append(
                MenuItem(
                    value=det.spec.key,
                    label=det.spec.display_name,
                    detail=f"({det.spec.key}){same_note}",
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
            chosen_model = Prompt.ask(
                f"[bold]Evaluator model for {spec.display_name}[/bold] "
                f"[dim](Enter for default · {spec.model_hint})[/dim]",
                default="",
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
                images=images,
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

    if any(name == "website.html" for name, _ in website_files):
        result.protocol = "local-html-single-pass-v1"
    if reviews:
        result.flags.append("sampled_viewer_checks")
    if recording and recording.artifact and not website_url:
        result.flags.append("hosted_access_unverified")
    score_json, score_md = save_score_outputs(run, result)
    run.score = result.to_summary(score_json)
    run.write_manifest()
    # Save evaluator as default only if none was configured yet (don't clobber setup default on --evaluator override)
    if not cfg.default_evaluator and not used_setup_default and evaluator_key in EVALUATORS_BY_KEY:
        cfg.default_evaluator = evaluator_key
        cfg.default_evaluator_model = evaluator_model
    save_config(cfg)

    print_score_result(console, result, score_json, score_md)
    return 0


def run_tmux_config(console: Console, *, reset: bool = False) -> int:
    """Interactive wizard to generate/customize the nerd-bench tmux cockpit config."""
    print_banner(console, "tmux Cockpit Configuration")
    cfg = load_config()
    settings = cfg.tmux

    if reset:
        conf_path = ensure_tmux_conf(settings, overwrite=True)
        console.print(f"[bold green]✓ Regenerated default tmux config:[/bold green] [cyan]{conf_path}[/cyan]\n")
        return 0

    if not tmux_executable():
        console.print(
            "[yellow]tmux was not detected on PATH.[/yellow] "
            "You can still generate the config now and install tmux later.\n"
        )

    session_name = Prompt.ask(
        "[bold]tmux session name[/bold]",
        default=settings.session_name or "nerd-bench",
        console=console,
    ).strip() or "nerd-bench"

    layout_choice = single_select(
        console,
        "Default layout for simultaneous runs",
        [
            MenuItem(
                value="dashboard",
                label="Dashboard (Recommended)",
                detail="Agents above commands and scores, separate windows on small screens",
            ),
            MenuItem(
                value="windows",
                label="Windows",
                detail="Window 0: Scorer & Prompts · Windows 1..N: One full window per agent",
            ),
            MenuItem(
                value="grid",
                label="Tiled Grid",
                detail="Window 0: Scorer & Prompts · Window 1: All agents side-by-side in panes",
            ),
        ],
    )
    if not layout_choice:
        console.print("[dim]Canceled.[/dim]")
        return 130

    default_agents: list[str] = []
    if cfg.agents:
        agent_items = [
            MenuItem(
                value=key,
                label=profile.display_name,
                detail=f"({key})",
            )
            for key, profile in sorted(cfg.agents.items())
        ]
        pre = set(settings.default_agents) if settings.default_agents else set(cfg.agents.keys())
        chosen = multi_select(
            console,
            "Default agents to launch together in tmux",
            agent_items,
            preselected=pre,
        )
        if chosen is None:
            console.print("[dim]Canceled.[/dim]")
            return 130
        default_agents = chosen
    else:
        console.print(
            "[dim]No agents configured yet — run [bold]uv run nerd-bench setup[/bold] first "
            "to pick default agents.[/dim]"
        )

    inherit_user = Confirm.ask(
        "Inherit your personal ~/.tmux.conf before applying nerd-bench defaults?",
        default=settings.inherit_user_tmux_conf,
        console=console,
    )

    settings.session_name = session_name
    settings.layout = layout_choice
    settings.default_agents = default_agents
    settings.inherit_user_tmux_conf = inherit_user
    conf_path = ensure_tmux_conf(settings, overwrite=True)
    settings.config_file = str(conf_path)
    save_config(cfg)

    summary = Table(show_header=False, box=None, padding=(0, 1))
    summary.add_column("Field", style="bold cyan", width=18)
    summary.add_column("Value")
    summary.add_row("tmux.conf", f"[white]{conf_path}[/white]")
    summary.add_row("Session name", session_name)
    summary.add_row("Layout", layout_choice)
    summary.add_row(
        "Default agents",
        ", ".join(default_agents) if default_agents else "[dim](ask each time)[/dim]",
    )
    summary.add_row("Inherit ~/.tmux.conf", "yes" if inherit_user else "no")
    console.print()
    console.print(Panel(summary, title="[bold]tmux Cockpit Configured[/bold]", title_align="left", border_style="green"))
    console.print(
        "[dim]Launch anytime with [bold cyan]uv run nerd-bench tmux start[/bold cyan] "
        "(or [bold cyan]uv run nerd-bench tmux start claude codex[/bold cyan]).[/dim]\n"
    )
    return 0


def _auto_plan(run: RunRecord) -> LaunchPlan:
    if run.kind not in ("codex", "claude"):
        raise ValueError("Auto-score supports Codex and Claude Code. Use manual mode for other agents.")
    return LaunchPlan(
        argv=[sys.executable, "-m", "nerd_bench.progress", "--start", run.run_id],
        cwd=find_repo_root(), is_gui=False, notes=[], fresh_chat_hint="", pause_on_exit=False,
        env_overrides={"NERD_BENCH_CONFIG": str(config_path().resolve())},
    )


def run_auto(console: Console, target: str, retry: bool, website: Path | None) -> int:
    from .auto_score import auto_score
    import json
    import re

    cfg = load_config()
    try:
        run = cfg.find_run_by_id(target)
        match = re.fullmatch(r"([a-z0-9-]+)-(v[0-9]+)", target)
        if not run and match:
            root = Path(cfg.runs_dir).expanduser() / match[1] / match[2]
            manifest = root / "run.json"
            if manifest.is_file():
                saved = RunRecord.from_dict(json.loads(manifest.read_text(encoding="utf-8")))
                if saved.run_id == target and Path(saved.run_dir) == root and "auto" in saved.extra:
                    run = saved
        if not run:
            profile = cfg.get_profile(target)
            if retry or website or not profile or profile.kind not in ("codex", "claude"):
                raise ValueError("Choose a configured Codex or Claude profile or an exact run ID to resume.")
            run = _resolve_run_for_benchmark(console, cfg, target, fresh=False, reopen_run=None)
        if not run:
            return 1
        result = auto_score(run, retry=retry, website=website)
        if result:
            root = Path(run.run_dir)
            print_score_result(console, result, root / "score.json", root / "SCORECARD-RESULT.md")
        return 0
    except (OSError, ValueError, RuntimeError) as exc:
        console.print(str(exc), style="red", markup=False)
        return 1


def run_tmux_start(
    console: Console,
    *,
    agents: list[str] | None = None,
    layout: str | None = None,
    session_name: str | None = None,
    fresh: bool = False,
    replace_existing: bool = False,
    detached: bool = False,
    automatic: bool = False,
) -> int:
    """Launch a tmux cockpit with a scorer window and one or more simultaneous runs."""
    if not tmux_executable():
        console.print("[bold red]tmux is not installed.[/bold red] Install tmux and try again.")
        return 1

    try:
        repo_root = find_repo_root()
    except RuntimeError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        return 1

    cfg = load_config()
    if not cfg.agents and not agents:
        console.print(
            "[yellow]No agents are configured yet.[/yellow] "
            "Run [bold cyan]uv run nerd-bench setup[/bold cyan] first."
        )
        return 1

    active_session = session_name or cfg.tmux.session_name or "nerd-bench"
    attach_cmd = shlex.join(["uv", "run", "nerd-bench", "tmux", "attach", "--session", active_session])
    if session_exists(active_session) and not replace_existing:
        console.print(Text(f"tmux session '{active_session}' is already running.", style="yellow"))
        console.print(Text(f"List sessions on this server with {list_sessions_command()}"))
        if not detached and sys.stdin.isatty():
            action = single_select(
                console,
                f"Session '{active_session}' already exists",
                [
                    MenuItem("attach", "Attach to running session"),
                    MenuItem("replace", "Replace with fresh simultaneous runs"),
                    MenuItem("cancel", "Cancel"),
                ],
            )
            if action == "attach":
                return attach_cockpit_session(active_session)
            if action == "replace":
                replace_existing = True
            else:
                return 0
        else:
            console.print(Text(f"Attach with {attach_cmd}"))
            console.print("Use --session NAME for a separate cockpit or --replace to stop this session and start over.")
            return 1

    # Determine which agents to launch simultaneously
    selected_agents: list[str] = list(agents) if agents else []
    if not selected_agents:
        agent_items = []
        for key, profile in sorted(cfg.agents.items()):
            latest = profile.latest_run
            if latest and latest.is_valid and not latest.is_used and not fresh:
                next_info = f"launches {latest.version_tag}"
            else:
                next_info = f"auto-creates v{profile.next_version}"
            agent_items.append(
                MenuItem(value=key, label=profile.display_name, detail=f"({key}) · {next_info}")
            )
        pre = (
            set(cfg.tmux.default_agents) & set(cfg.agents.keys())
            if cfg.tmux.default_agents
            else set(cfg.agents.keys())
        )
        picked = multi_select(
            console,
            "Select agents to launch simultaneously in tmux",
            agent_items,
            preselected=pre,
        )
        if not picked:
            console.print("[dim]Canceled.[/dim]")
            return 0
        selected_agents = picked

    print_banner(console, f"tmux Cockpit · {active_session}")
    if automatic:
        if not cfg.default_evaluator or not cfg.default_evaluator_model:
            console.print("Configure an evaluator and model with setup first.")
            return 1
        for query in selected_agents:
            profile = cfg.get_profile(query)
            if not profile or profile.kind not in ("codex", "claude"):
                console.print("Choose only configured Codex or Claude agents for --auto-score.")
                return 1
    planned_runs: list[tuple[RunRecord, LaunchPlan]] = []
    for agent_query in selected_agents:
        try:
            rec = _resolve_run_for_benchmark(
                console,
                cfg,
                agent_query,
                fresh=fresh,
                reopen_run=None,
            )
        except Exception as exc:
            console.print(f"[bold red]Error preparing {agent_query}:[/bold red] {exc}")
            return 1
        if not rec:
            return 1
        plan = _auto_plan(rec) if automatic else build_launch_plan(rec)
        planned_runs.append((rec, plan))

    try:
        info = start_cockpit_session(
            repo_root=repo_root,
            settings=cfg.tmux,
            runs=planned_runs,  # type: ignore[arg-type]
            layout=layout,
            session_name=active_session,
            replace_existing=replace_existing,
        )
    except Exception as exc:
        console.print(f"[bold red]Could not start tmux cockpit:[/bold red] {exc}")
        return 1

    if not automatic:
        for rec, _ in planned_runs:
            rec.mark_launched()
        save_config(cfg)

    if (layout or cfg.tmux.layout) == "dashboard" and info.layout == "windows":
        console.print("Using separate agent windows because the dashboard would be too small.")
    table = Table(title=f"tmux session '{info.session_name}' ready", border_style="green", title_justify="left")
    table.add_column("Window", style="bold cyan", width=8)
    table.add_column("Name", style="bold white")
    table.add_column("Contents", style="dim")
    for idx, name, desc in info.windows:
        table.add_row(str(idx), name, desc)
    console.print(table)
    console.print(
        f"[dim]Config: {info.config_file}  ·  Buffers pre-loaded: 1-check, 2-prompt1, 3-prompt2 (Ctrl+b =)[/dim]"
    )

    if detached:
        console.print(Text(f"✓ Started detached. Attach with {attach_cmd}", style="green"))
        return 0

    return attach_cockpit_session(info.session_name)


def run_tmux_menu(console: Console) -> int:
    """Interactive hub for `uv run nerd-bench tmux`."""
    print_banner(console, "tmux Cockpit")
    cfg = load_config()
    session = cfg.tmux.session_name or "nerd-bench"
    running = session_exists(session)

    items: list[MenuItem] = []
    if running:
        items.append(
            MenuItem("attach", f"Attach to running session ({session})", "Rejoin active runs & scorer")
        )
    items.append(
        MenuItem(
            "start",
            "Start simultaneous runs + scorer",
            f"Layout: {cfg.tmux.layout} · auto-versions runs",
        )
    )
    items.append(
        MenuItem(
            "config",
            "Configure tmux cockpit & tmux.conf",
            str(cfg.tmux.resolved_config_file()),
        )
    )
    if running:
        items.append(MenuItem("kill", f"Stop running session ({session})", "Kills tmux bench session"))
    items.append(MenuItem("quit", "Back / Quit"))

    choice = single_select(console, "tmux Cockpit", items)
    if not choice or choice == "quit":
        return 0
    if choice == "attach":
        return attach_cockpit_session(session)
    if choice == "start":
        return run_tmux_start(console)
    if choice == "config":
        return run_tmux_config(console)
    if choice == "kill":
        if kill_cockpit_session(session):
            console.print(f"[green]Stopped tmux session '{session}'.[/green]")
        else:
            console.print(f"[yellow]Session '{session}' was not running.[/yellow]")
        return 0
    return 0


def _safe_delete_run_dir(run_dir: Path, runs_root: Path, repo_root: Path | None) -> bool:
    """Safely delete a run directory only if it lives strictly inside runs_root."""
    resolved = run_dir.expanduser().resolve()
    root = runs_root.expanduser().resolve()
    if resolved == root or root not in resolved.parents:
        return False
    if repo_root is not None and (resolved == repo_root or repo_root in resolved.parents):
        return False
    if not resolved.exists():
        return False
    shutil.rmtree(resolved)
    # Clean up empty <runs_root>/<agent>/ folder if nothing remains inside it
    parent = resolved.parent
    if parent != root and root in parent.parents and parent.is_dir():
        try:
            if not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
    return True


def run_clear(
    console: Console,
    *,
    targets: list[str] | None = None,
    clear_all: bool = False,
    keep_files: bool = False,
    assume_yes: bool = False,
) -> int:
    """Clear selected or all existing benchmark runs from history and disk."""
    print_banner(console, "Clear Runs")
    cfg = load_config()

    all_runs: list[RunRecord] = [
        run
        for key in sorted(cfg.agents)
        for run in cfg.agents[key].runs
    ]
    if not all_runs:
        console.print("[dim]No existing runs to clear.[/dim]\n")
        return 0

    selected: list[RunRecord] = []
    seen_ids: set[str] = set()

    if clear_all:
        selected = list(all_runs)
    elif targets:
        for ref in targets:
            found_run = cfg.find_run_by_id(ref)
            if found_run:
                if found_run.run_id not in seen_ids:
                    seen_ids.add(found_run.run_id)
                    selected.append(found_run)
                continue
            profile = cfg.get_profile(ref)
            if profile and profile.runs:
                for run in profile.runs:
                    if run.run_id not in seen_ids:
                        seen_ids.add(run.run_id)
                        selected.append(run)
                continue
            console.print(f"[yellow]No run or agent matched '{ref}'.[/yellow]")
        if not selected:
            return 1
    else:
        items = [
            MenuItem(
                value=run.run_id,
                label=f"{run.run_id}  ({run.display_name})",
                detail=f"{run.status_label} · {run.run_dir}",
            )
            for run in all_runs
        ]
        chosen_ids = multi_select(
            console,
            "Select runs to clear (press 'a' for all)",
            items,
            preselected=set(),
        )
        if not chosen_ids:
            console.print("[dim]No runs cleared.[/dim]\n")
            return 0
        for run_id in chosen_ids:
            found = cfg.find_run_by_id(run_id)
            if found:
                selected.append(found)

    session = cfg.tmux.session_name or "nerd-bench"
    if not keep_files and session_exists(session):
        console.print(
            Text(f"Clearing runs leaves tmux session '{session}' running. "
                 "If selected runs are open, stop the cockpit first with uv run nerd-bench tmux kill. "
                 f"Check with {list_sessions_command()}.", style="yellow")
        )

    table = Table(title="Runs to clear", border_style="yellow", title_justify="left")
    table.add_column("Run ID", style="bold cyan")
    table.add_column("Agent", style="bold white")
    table.add_column("Status", style="dim")
    table.add_column("Directory", style="dim")
    for run in selected:
        table.add_row(run.run_id, run.display_name, run.status_label, run.run_dir)
    console.print(table)

    action_desc = (
        f"Remove {len(selected)} run(s) from history (keeping files on disk)?"
        if keep_files
        else f"Delete {len(selected)} run(s) from disk and history?"
    )
    if not assume_yes:
        if not Confirm.ask(f"[bold yellow]{action_desc}[/bold yellow]", default=False, console=console):
            console.print("[dim]Canceled.[/dim]\n")
            return 0

    try:
        repo_root: Path | None = find_repo_root()
    except RuntimeError:
        repo_root = None
    runs_root = Path(cfg.runs_dir)

    from contextlib import ExitStack

    deleted_dirs = 0
    with ExitStack() as locks:
        for run in selected:
            if Path(run.run_dir).is_dir():
                try:
                    locks.enter_context(exclusive(Path(run.run_dir) / ".score.lock"))
                except RuntimeError:
                    console.print(f"{run.run_id} is active. Wait for scoring to finish.")
                    return 1
        for run in selected:
            if not keep_files:
                if _safe_delete_run_dir(Path(run.run_dir), runs_root, repo_root):
                    deleted_dirs += 1
            profile = cfg.agents.get(run.agent)
            if profile:
                profile.runs = [r for r in profile.runs if r.run_id != run.run_id]
        save_config(cfg)
    if keep_files:
        console.print(
            f"\n[bold green]✓ Cleared {len(selected)} run(s) from history[/bold green] "
            "[dim](files kept on disk).[/dim]\n"
        )
    else:
        console.print(
            f"\n[bold green]✓ Cleared {len(selected)} run(s)[/bold green] "
            f"[dim](removed {deleted_dirs} folder(s) from disk; configured agents & evaluator kept).[/dim]\n"
        )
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

    if tmux_executable():
        running_tag = " (running)" if session_exists(cfg.tmux.session_name or "nerd-bench") else ""
        items.append(
            MenuItem(
                value="tmux",
                label=f"tmux cockpit (multi-run + scorer){running_tag}",
                detail="Run multiple agents simultaneously alongside the scorer window",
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
        items.append(
            MenuItem(
                value="clear",
                label="Clear existing runs…",
                detail="Delete old run workspaces and reset run history",
            )
        )
    items.append(MenuItem(value="status", label="View run history & scores", detail=cfg.runs_dir))
    items.append(MenuItem(value="setup", label="Run setup / add agents", detail=cfg.runs_dir))
    items.append(MenuItem(value="prompts", label="Show benchmark prompts", detail="Copy-paste cheatsheet"))
    items.append(MenuItem(value="quit", label="Quit"))

    choice = single_select(console, "What would you like to do?", items)
    if not choice or choice == "quit":
        return 0
    if choice == "tmux":
        return run_tmux_menu(console)
    if choice == "score":
        return run_score(console)
    if choice == "reopen":
        return _reopen_menu(console, cfg)
    if choice == "clear":
        return run_clear(console)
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
        "-m",
        "--model",
        metavar="MODEL",
        help="With --benchmark, override the agent's configured default model for this run.",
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
    setup_parser.add_argument(
        "-e",
        "--evaluator",
        metavar="CLI",
        help="Set the consistent AI evaluator CLI used across all runs (claude, codex, gemini, agy, opencode).",
    )
    setup_parser.add_argument(
        "--evaluator-model",
        metavar="MODEL",
        help="Optional model to pin for the consistent AI evaluator.",
    )

    watch = subparsers.add_parser("watch", help="Follow live auto-score activity without starting a run.")
    watch.add_argument("run_ids", nargs="+", help="One or more run IDs")

    auto = subparsers.add_parser("auto-score", help="Run and score Codex or Claude unattended (uses credits).")
    auto.add_argument("target", help="Configured agent key to start, exact run ID to resume")
    auto.add_argument("--website", type=Path, help="Confirm the first local delivery after an ambiguous reply")
    auto.add_argument("--retry", action="store_true", help="Allow repeating an interrupted paid phase")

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

    tmux_parser = subparsers.add_parser(
        "tmux",
        help="Configure and launch a tmux cockpit with a scorer window and simultaneous runs.",
    )
    tmux_sub = tmux_parser.add_subparsers(dest="tmux_action")

    tmux_cfg = tmux_sub.add_parser(
        "config",
        help="Generate or customize ~/.config/nerd-bench/tmux.conf and cockpit defaults.",
    )
    tmux_cfg.add_argument(
        "--reset",
        action="store_true",
        help="Regenerate the default nerd-bench tmux.conf file.",
    )

    tmux_start = tmux_sub.add_parser(
        "start",
        help="Launch a tmux session with Window 0 (scorer & prompts) and simultaneous agent runs.",
    )
    tmux_start.add_argument("--auto-score", action="store_true", help="Run and grade unattended (uses credits)")
    tmux_start.add_argument(
        "agents",
        nargs="*",
        help="Agent keys to launch simultaneously (e.g. claude codex). Omit to pick from a menu.",
    )
    tmux_start.add_argument(
        "--layout",
        choices=("dashboard", "windows", "grid"),
        help="Dashboard with agents above controls, individual windows, or a separate grid.",
    )
    tmux_start.add_argument(
        "--session",
        metavar="NAME",
        help="tmux session name (defaults to configured name, usually 'nerd-bench').",
    )
    tmux_start.add_argument(
        "--fresh",
        action="store_true",
        help="Force fresh versioned runs even if the latest version hasn't been launched yet.",
    )
    tmux_start.add_argument(
        "--replace",
        action="store_true",
        help="Replace an existing tmux session with the same name.",
    )
    tmux_start.add_argument(
        "--detached",
        action="store_true",
        help="Create the tmux session in the background without attaching.",
    )

    tmux_attach = tmux_sub.add_parser("attach", help="Attach to the running nerd-bench tmux session.")
    tmux_attach.add_argument("--session", metavar="NAME", help="tmux session name.")

    tmux_kill = tmux_sub.add_parser("kill", help="Stop the running nerd-bench tmux session.")
    tmux_kill.add_argument("--session", metavar="NAME", help="tmux session name.")

    clear_parser = subparsers.add_parser(
        "clear",
        help="Delete selected or all existing benchmark runs from disk and history.",
    )
    clear_parser.add_argument(
        "targets",
        nargs="*",
        help="Run IDs or agent keys to clear (e.g. claude-v1, codex). Omit to pick from a menu.",
    )
    clear_parser.add_argument(
        "--all",
        action="store_true",
        help="Clear all runs across every configured agent (keeps agent profiles & evaluator).",
    )
    clear_parser.add_argument(
        "--keep-files",
        action="store_true",
        help="Remove runs from history without deleting their folders on disk.",
    )
    clear_parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip the confirmation prompt.",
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
            model_override=args.model,
            same_terminal=args.same_terminal,
            skip_pause=args.yes,
            no_launch=args.no_launch,
        )

    if args.command == "setup":
        return run_setup(
            console,
            runs_dir_arg=args.runs_dir,
            evaluator_arg=args.evaluator,
            evaluator_model_arg=args.evaluator_model,
        )
    if args.command == "watch":
        from .progress import watch
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            console.print("Watch needs an interactive terminal. Use nerd-bench runs for a snapshot.")
            return 1
        watch(args.run_ids)
        return 0
    if args.command == "auto-score":
        return run_auto(console, args.target, args.retry, args.website)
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
    if args.command == "tmux":
        cfg = load_config()
        if args.tmux_action == "config":
            return run_tmux_config(console, reset=args.reset)
        if args.tmux_action == "start":
            return run_tmux_start(
                console,
                agents=args.agents or None,
                layout=args.layout,
                session_name=args.session,
                fresh=args.fresh,
                replace_existing=args.replace,
                detached=args.detached,
                automatic=args.auto_score,
            )
        if args.tmux_action == "attach":
            name = args.session or cfg.tmux.session_name or "nerd-bench"
            if not session_exists(name):
                console.print(f"[yellow]No running tmux session named '{name}'.[/yellow]")
                return 1
            return attach_cockpit_session(name)
        if args.tmux_action == "kill":
            name = args.session or cfg.tmux.session_name or "nerd-bench"
            if kill_cockpit_session(name):
                console.print(f"[green]Stopped tmux session '{name}'.[/green]")
                return 0
            console.print(f"[yellow]No running tmux session named '{name}'.[/yellow]")
            return 1
        return run_tmux_menu(console)
    if args.command == "clear":
        return run_clear(
            console,
            targets=args.targets or None,
            clear_all=args.all,
            keep_files=args.keep_files,
            assume_yes=args.yes,
        )
    if args.command in ("status", "runs"):
        return run_status(console)
    if args.command == "prompts":
        print_prompts(console)
        return 0

    return run_interactive_home(console)


if __name__ == "__main__":
    raise SystemExit(main())
