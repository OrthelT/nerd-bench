"""Spawn benchmark agent sessions in a separate terminal window."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys


@dataclass(frozen=True)
class TerminalLaunchResult:
    """Outcome of attempting to launch a command in a new terminal window."""

    launched: bool
    terminal_name: str | None
    script_path: Path
    error: str | None = None


def write_launch_script(
    *,
    run_dir: Path,
    argv: list[str],
    cwd: Path,
    env_overrides: dict[str, str],
    pause_on_exit: bool = True,
) -> Path:
    """Write an executable launcher script inside <run_dir> (outside wcapi/)."""
    lines = [
        "#!/usr/bin/env bash",
        "set -u",
        f"cd {shlex.quote(str(cwd))}",
    ]
    for key, value in env_overrides.items():
        lines.append(f"export {key}={shlex.quote(value)}")
    lines.append(shlex.join(argv))
    if pause_on_exit:
        lines.append("status=$?")
        lines.append('echo ""')
        lines.append('echo "[nerd-bench] Session ended (exit code $status). Press Enter to close."')
        lines.append("read -r _")

    script_path = run_dir / "launch.sh"
    script_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    script_path.chmod(0o755)
    return script_path


def _linux_terminal_argv(
    binary_name: str,
    exe: str,
    *,
    script: Path,
    cwd: Path,
    title: str,
) -> list[str]:
    """Build the command-line invocation for a specific Linux terminal emulator."""
    name = Path(binary_name).name
    if name == "xdg-terminal-exec":
        return [exe, f"--title={title}", f"--dir={cwd}", "--", "bash", str(script)]
    if name == "ghostty":
        return [exe, f"--title={title}", f"--working-directory={cwd}", "-e", "bash", str(script)]
    if name == "kitty":
        return [exe, "--title", title, "--directory", str(cwd), "bash", str(script)]
    if name == "alacritty":
        return [exe, "--title", title, "--working-directory", str(cwd), "-e", "bash", str(script)]
    if name == "foot":
        return [exe, "--title", title, "--working-directory", str(cwd), "bash", str(script)]
    if name == "wezterm":
        return [exe, "start", "--cwd", str(cwd), "--", "bash", str(script)]
    if name == "gnome-terminal":
        return [exe, f"--title={title}", f"--working-directory={cwd}", "--", "bash", str(script)]
    if name == "konsole":
        return [exe, "--workdir", str(cwd), "-e", "bash", str(script)]
    if name == "xfce4-terminal":
        return [exe, f"--title={title}", f"--working-directory={cwd}", "-e", f"bash {shlex.quote(str(script))}"]
    if name == "tilix":
        return [exe, "-t", title, "-w", str(cwd), "-e", f"bash {shlex.quote(str(script))}"]
    if name == "xterm":
        return [exe, "-T", title, "-e", "bash", str(script)]
    # Generic fallback (e.g. x-terminal-emulator or custom $TERMINAL)
    return [exe, "-e", "bash", str(script)]


def _applescript_quote(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def build_terminal_command(
    *,
    script: Path,
    cwd: Path,
    title: str,
) -> tuple[str, list[str], bool] | None:
    """Select an available terminal emulator.

    Returns (display_name, argv, wait_for_exit) or None if no separate terminal
    can be opened automatically.
    """
    # 1. macOS
    if sys.platform == "darwin":
        term_prog = os.environ.get("TERM_PROGRAM", "").lower()
        for candidate in ("ghostty", "kitty", "alacritty", "wezterm"):
            if candidate in term_prog:
                exe = shutil.which(candidate)
                if exe:
                    return (
                        candidate,
                        _linux_terminal_argv(candidate, exe, script=script, cwd=cwd, title=title),
                        False,
                    )

        osascript = shutil.which("osascript")
        if osascript:
            shell_cmd = f"bash {shlex.quote(str(script))}"
            escaped = _applescript_quote(shell_cmd)
            if "iterm" in term_prog:
                apple = (
                    'tell application "iTerm"\n'
                    "  create window with default profile\n"
                    f'  tell current session of current window to write text "{escaped}"\n'
                    "  activate\n"
                    "end tell"
                )
                return ("iTerm2", [osascript, "-e", apple], True)
            apple = (
                'tell application "Terminal"\n'
                f'  do script "{escaped}"\n'
                "  activate\n"
                "end tell"
            )
            return ("Terminal.app", [osascript, "-e", apple], True)
        return None

    # 2. WSL with Windows Terminal
    if os.environ.get("WSL_DISTRO_NAME"):
        wt = shutil.which("wt.exe")
        if wt:
            distro = os.environ["WSL_DISTRO_NAME"]
            return (
                "Windows Terminal",
                [wt, "-w", "new", "wsl.exe", "-d", distro, "--", "bash", str(script)],
                False,
            )

    # 3. Linux GUI session (Wayland / X11)
    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        candidates: list[str] = []
        env_terminal = os.environ.get("TERMINAL", "").strip()
        if env_terminal:
            candidates.append(env_terminal)
        candidates.extend(
            [
                "xdg-terminal-exec",
                "ghostty",
                "kitty",
                "alacritty",
                "foot",
                "wezterm",
                "gnome-terminal",
                "konsole",
                "xfce4-terminal",
                "tilix",
                "x-terminal-emulator",
                "xterm",
            ]
        )
        seen: set[str] = set()
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            exe = shutil.which(candidate)
            if exe:
                return (
                    Path(candidate).name,
                    _linux_terminal_argv(candidate, exe, script=script, cwd=cwd, title=title),
                    False,
                )

    # 4. Inside tmux (split side-by-side so prompts stay visible!)
    if os.environ.get("TMUX"):
        tmux = shutil.which("tmux")
        if tmux:
            return ("tmux split pane", [tmux, "split-window", "-h", "bash", str(script)], True)

    return None


def launch_in_new_terminal(
    *,
    run_dir: Path,
    argv: list[str],
    cwd: Path,
    env_overrides: dict[str, str],
    title: str,
) -> TerminalLaunchResult:
    """Write launch.sh and open it in a new terminal window (or tmux split)."""
    script_path = write_launch_script(
        run_dir=run_dir,
        argv=argv,
        cwd=cwd,
        env_overrides=env_overrides,
    )
    selected = build_terminal_command(script=script_path, cwd=cwd, title=title)
    if not selected:
        return TerminalLaunchResult(
            launched=False,
            terminal_name=None,
            script_path=script_path,
            error="No desktop terminal emulator or tmux session detected.",
        )

    term_name, cmd, wait_for_exit = selected
    try:
        if wait_for_exit:
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                detail = (res.stderr or res.stdout).strip() or f"exit code {res.returncode}"
                return TerminalLaunchResult(
                    launched=False,
                    terminal_name=term_name,
                    script_path=script_path,
                    error=detail,
                )
        else:
            subprocess.Popen(
                cmd,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    except OSError as exc:
        return TerminalLaunchResult(
            launched=False,
            terminal_name=term_name,
            script_path=script_path,
            error=str(exc),
        )

    return TerminalLaunchResult(
        launched=True,
        terminal_name=term_name,
        script_path=script_path,
    )
