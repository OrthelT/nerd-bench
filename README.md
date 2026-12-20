<img width=1280 height=640 alt=nerd-bench-keepstar-social src=https://github.com/user-attachments/assets/cb8371d7-b58b-42af-81b4-4ea7f18a9c10 />

# Nerd-bench

Nerd-bench tests an AI agent's ability to analyze real data and present its findings clearly with minimal prompting. You give an agent two short prompts:

1. **Analyze** a frozen EVE Online nullsec market snapshot (Winter Coalition, **28 November 2026**).
2. **Share** the findings as a website a friend can open.

You score the analysis (12 points) and the website (8 points) separately on the [scorecard](SCORECARD.md) for **20 points total**.

> **For evaluators only:** Keep this README and [SCORECARD.md](SCORECARD.md) out of the agent's chat. Setup creates an isolated `wcapi/` workspace for each run.

### Requirements

- **Platform:** macOS or Linux (Windows users: [run inside WSL](REPLAY.md#windows)), ~1 GB of free disk space per run, and [uv](https://docs.astral.sh/uv/getting-started/installation/).
- **Coding agent:** Whatever coding agent you want to evaluate, already installed and signed in. You do **not** need an EVE account, API token, or database server.
- **EVE terms you'll see:** A *doctrine* is a group of ship builds called *fits* (a hull plus equipment). A fit meets its target when the market has enough parts for the required number of ships.

---

## 1. Get the repo

Clone this public repository:

```sh
git clone https://github.com/OrthelT/nerd-bench.git
cd nerd-bench
```

*(Prefer a ZIP? Downloading `nerd-bench.zip` from the [latest release](https://github.com/OrthelT/nerd-bench/releases/latest) gives you the **exact same files** as cloning—there is no difference. Unzip it once and `cd` into it. Either way, **do not unzip `wcapi.zip` or `market.db.gz`**; setup reads them directly.)*

## 2. Set up eval environments

Run the interactive setup wizard:

```sh
uv run nerd-bench setup
```

The wizard will:

1. Ask where to store eval runs (must be outside this repo, e.g. `~/nerd-runs`).
2. Scan your environment for installed coding agents (Claude Code, Codex CLI, Gemini CLI, Antigravity, OpenCode, Cursor, VS Code).
3. Let you pick one or more detected agents—or add any other agent for a generic setup (`wcapi.json` + clean workspace).
4. Create an isolated workspace and local market server per agent, verify all 16 MCP tools against the `2026-11-28` snapshot, and configure MCP automatically.

**What setup creates for each run:**

| Path | Purpose |
| --- | --- |
| `<runs>/<agent>/v1/market/` | Local market server, Python venv, and `wcapi.json` |
| `<runs>/<agent>/v1/wcapi/` | **The agent's workspace** *(ignore its own README)* |
| `<runs>/<agent>/v1/run.json` | Run metadata (run ID, version, timestamps, snapshot date) |
| `<runs>/<agent>/v1/score.json` | Recorded structured score (written after running `score`) |

## 3. Launch a benchmark

Start from the interactive launcher:

```sh
uv run nerd-bench
```

Or launch a configured agent directly:

```sh
uv run nerd-bench --benchmark <agent>
```

**Two-window workflow:** `nerd-bench` opens the agent in a **new terminal window** (or tmux split pane) and keeps your current terminal open with the step-by-step evaluator guide and copy-pasteable prompts right beside it. *(Prefer to run inline? Pass `--same-terminal`.)*

**tmux cockpit (multi-run + scorer):** If you use `tmux`, run multiple agents simultaneously alongside a dedicated scorer window:

```sh
uv run nerd-bench tmux config            # generate ~/.config/nerd-bench/tmux.conf & choose layout
uv run nerd-bench tmux start             # launch Window 0 (prompts + scorer) & simultaneous runs
uv run nerd-bench tmux start claude codex --layout grid   # tiled side-by-side panes
```

The tmux cockpit enables mouse clicks/scrolling, pins each `Run ID` to its pane header, inherits your `~/.tmux.conf` (optional), and pre-loads `1-check`, `2-prompt1`, and `3-prompt2` into named tmux paste buffers (press `Ctrl+b =` in any agent pane to paste a prompt directly). Use `uv run nerd-bench tmux attach` / `kill` to manage the session.

**Automatic run versioning:** The first launch uses `v1`. Each subsequent `uv run nerd-bench --benchmark <agent>` automatically provisions a fresh, verified workspace (`v2`, `v3`, …) so earlier runs and artifacts are never overwritten.

- Score a completed run with an AI evaluator: `uv run nerd-bench score` *(or `uv run nerd-bench score <run-id>`)*
- Reopen an existing run workspace without creating a new version: `uv run nerd-bench --benchmark <agent> --run <run-id>` *(or `--run latest`)*
- Inspect run history & recorded scores: `uv run nerd-bench runs` *(or `status`)*
- Print the copy-paste prompts anytime: `uv run nerd-bench prompts`

## 4. Check the connection in a disposable chat

Before scoring anything, send this test message to confirm the local market server is live:

```text
Call wcapi's get_freshness tool and show me the five table timestamps.
```

- Confirm the agent makes a real tool call and **all five timestamps start with `2026-11-28`**.
- If the dates differ or it asks for a server token, see [Troubleshooting](REPLAY.md#troubleshooting).
- Once it passes, start a **fresh chat** in the same workspace (e.g. `/new` in Codex, `/clear` in Claude Code). Only the next two prompts count.

## 5. Send the two prompts

### Prompt 1 — Analysis

Copy and send the entire block below *(you may omit the first line only if the environment already reports 28 November 2026 as today; if your client has no project context, include the same [optional background](REPLAY.md#optional-context-and-follow-up) for every model)*:

```text
We're looking at our Saturday market snapshot. Treat 28 November 2026 as today.

let's try the wcmkt mcp server. Come up with some challenging analysis, say modeling doctrine items that are seeing significantly higher market volume in the last week. Predicting doctrine items likely to run out of stock within three days, etc.
```

Wait for the finished analysis, then copy or save the reply so the AI scorer can grade it.

### Prompt 2 — Website

In the **same chat**, send:

```text
this is terrific. can you persist this as an artifact I can share with a friend? Like a website?
```

**While the agent works:**
- **Don't steer it:** Avoid suggesting a design, method, or specific items, and keep examples or screenshots out of the chat.
- **If asked about visibility** (and you approve public sharing): reply `"data isn't sensitive"`, and `"sure"` if asked whether anyone with the link can view it. Use a new site for each run.
- **Prefer private or no publishing?** Accept a self-contained HTML file instead.

## 6. Score with an AI evaluator

Stop at the first complete website delivery, then run:

```sh
uv run nerd-bench score
```

*(Or target a specific run directly: `uv run nerd-bench score claude-v1`.)*

The scorer will:

1. **Auto-discover workspace artifacts** — detects HTML, Markdown, and supporting files the agent created inside `wcapi/` and runs deterministic checks (viewport meta, responsive CSS, external vs. self-contained offline assets).
2. **Collect the analysis output** — read directly from your clipboard, load a saved transcript file, or paste in the terminal (and optionally fetch a hosted website URL).
3. **Let you choose an evaluator model** — pick any installed CLI (`claude`, `codex`, `gemini`, `agy`, `opencode`) and optional `--model`, or export the blinded grading prompt (`--export-prompt`).
4. **Grade & record results** — evaluates all 10 criteria blinded against [SCORECARD.md](SCORECARD.md) and the 28 November 2026 ground-truth checks, verifies the arithmetic (`/12` analysis + `/8` website = `/20` total), prints a full breakdown with evidence, and writes both `<run>/score.json` and `<run>/SCORECARD-RESULT.md`.

*(You can still grade manually with [SCORECARD.md](SCORECARD.md) if you prefer.)*

**To compare another model or re-run cleanly:**
- Run `uv run nerd-bench --benchmark <agent>` again—it automatically creates the next version (`v2`, `v3`, …) with a clean workspace—or run `uv run nerd-bench setup` to add another agent.
- Run `uv run nerd-bench runs` to see all versioned runs alongside their recorded scores.
- Keep budgets and tool access comparable across runs *(a full analysis can take hundreds of MCP calls)*.

## Future features

- **Result aggregation:** Aggregate recorded `score.json` files across versioned runs, agents, and tested models into side-by-side leaderboards, per-criterion breakdowns, multi-run averages/variance, inter-evaluator comparisons, and CSV/JSON/Markdown exports. Every scored run already writes a structured `score.json` manifest so existing runs will feed directly into aggregation once implemented.

---

[Windows, manual setup & troubleshooting](REPLAY.md) · [Evaluator scorecard](SCORECARD.md)
