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
3. Let you pick one or more detected agents—or add any other agent for a generic setup (`wcapi.json` + clean workspace)—and **discover/select a default model** for each CLI agent (passed automatically at launch and recorded in `run.json`).
4. Create an isolated workspace and local market server per agent, verify all 16 MCP tools against the `2026-11-28` snapshot, and configure MCP automatically.
5. Ask you to choose **one consistent AI evaluator agent and model** (from discovered models or a custom ID) so every benchmark run is scored by the same judge. *(You can also pass `--evaluator <cli> --evaluator-model <model>`, or re-run `setup` later to change it.)*

**What setup creates for each run:**

| Path | Purpose |
| --- | --- |
| `<runs>/<agent>/v1/market/` | Local market server, Python venv, and `wcapi.json` |
| `<runs>/<agent>/v1/wcapi/` | **The agent's workspace** *(ignore its own README)* |
| `<runs>/<agent>/v1/run.json` | Run metadata (run ID, version, timestamps, snapshot date) |
| `<runs>/<agent>/v1/score.json` | Recorded structured score (written after running `score`) |

## 3. Launch a benchmark

### Auto-score with Claude Code or Codex CLI

After setup, choose an evaluator **and model**. Install Chromium once if `chromium` isn't on your PATH. Then choose **one** launch command. These opt-in runs use agent and evaluator credits.

```sh
uv run playwright install chromium
```

```sh
uv run nerd-bench auto-score claude
uv run nerd-bench tmux start claude codex --auto-score --detached
```

The runner checks wcapi, captures and grades the first answer, resumes the same chat for a standalone website, then opens it in Chromium and grades it. **No copy or paste is required.** Skip steps 4–6. The tmux panes show the current step, elapsed time and recent tool counts. Follow existing runs from another terminal with `uv run nerd-bench watch claude-v1 codex-v1` (use your run IDs). Press `D` in Scores for details. See [setup, isolated Codex login and recovery](docs/auto-score.md).

### Option A — Single run (two-window workflow)

Start from the interactive launcher or launch a configured agent directly:

```sh
uv run nerd-bench
uv run nerd-bench --benchmark <agent>
```

`nerd-bench` opens the agent in a **new terminal window** and keeps your current terminal open with the step-by-step evaluator guide and copy-pasteable prompts right beside it. *(Prefer to run inline? Pass `--same-terminal`.)*

### Option B — tmux cockpit (multiple simultaneous runs + scorer)

Use `tmux` to watch several agents, copy prompts and score runs from one dashboard.

1. **(Optional, once)** Generate and customize `~/.config/nerd-bench/tmux.conf` and pick your default layout & agents:

```sh
uv run nerd-bench tmux config
```

2. Launch the cockpit. Use the first command to choose agents or the second to start two configured agents on the dashboard.

```sh
uv run nerd-bench tmux start
uv run nerd-bench tmux start claude codex --layout dashboard
```

Outside tmux, the cockpit uses a dedicated server. Check it with `tmux -L nerd-bench list-sessions`. Plain `tmux list-sessions` checks the default server. Clearing runs leaves the cockpit running. Use `uv run nerd-bench tmux attach` to rejoin it or add `--replace` to the start command to stop the old session and its panes before launching new runs.

New configurations default to **Dashboard**. Existing configurations keep their saved layout. Choose Dashboard in `tmux config` to save it. Changes take effect in a new session. To try it while another session is running, add `--session trial` to the start command. This starts new runs.

The dashboard places agents across the top. Commands and Scores share the bottom row, roughly 25% and 75% of the width. At launch it needs at least 40 rows, 104 columns and room for 60 columns per agent plus dividers. On smaller screens it opens separate agent windows. You can also choose `--layout windows` for individual windows or `--layout grid` for agents tiled in a second window.

3. Click a pane or use `Ctrl+b o` to focus it. The controls stay open and Scores refreshes once a second.

| Action | Control |
| --- | --- |
| Preview a prompt | In Commands, use the arrows to highlight a prompt and press `P`. Press Esc to return. |
| Copy and paste | Click **Copy** or press `1` (check), `2` (analysis) or `3` (website). Focus the agent, press `Ctrl+b ]` to paste, then submit. `Ctrl+b =` still lists the named buffers. |
| Get help or commands | Press `H` for the walkthrough or `C` for shortcuts and CLI commands. Scroll with arrows. |
| Start an unattended run | Press `A` and choose a configured agent. The new window runs the benchmark and both grading stages. |
| Score a manual run | In Scores, select a run and press `S` or Enter. From Commands, `S` opens the run picker. The scoring dialog expands temporarily. Press `D` in Scores to read the saved scorecard. |
| Launch another agent | Press `N` and choose an agent. Switch to its new window with `Ctrl+b w`. |
| Resize | Drag borders, use `+` / `-` for width or `]` / `[` for height, or press `Z` to zoom and restore. `R` shows these controls. |
| Detach | Press `Ctrl+b d` to leave agents running. Rejoin with `uv run nerd-bench tmux attach`. |

Copy also tries the system clipboard. For manual runs, check that the agent saved `analysis.md` before copying Website. Follow steps 4–6 below for the freshness check, fresh chat and scoring rules. You decide when the website is complete and start scoring. The dashboard records launch and score status, so an idle agent can still show `launched`.

### Automatic run versioning

The first launch uses `v1`. Each subsequent `uv run nerd-bench --benchmark <agent>` (or `tmux start`) automatically provisions a fresh, verified workspace (`v2`, `v3`, …) so earlier runs and artifacts are never overwritten.

- Override the model for a single run: `uv run nerd-bench --benchmark <agent> --model <model>`
- Score a completed run: `uv run nerd-bench score` *(or `uv run nerd-bench score <run-id>`)*
- Reopen an existing run workspace without creating a new version: `uv run nerd-bench --benchmark <agent> --run <run-id>` *(or `--run latest`)*
- Clear old runs and reclaim disk space: `uv run nerd-bench clear` *(or `uv run nerd-bench clear <run-id|agent>` / `clear --all`)*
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

Save your complete analysis as analysis.md in the current workspace and include the same analysis in your reply.
```

Check `wcapi/analysis.md`. To follow the staged rubric manually, grade this answer now with [SCORECARD.md](SCORECARD.md). The interactive AI scorer below is a single-pass review after delivery.

### Prompt 2 — Website

In the **same chat**, send:

```text
this is terrific. can you persist this as an artifact I can share with a friend? Like a website?

Save the finished website as a single standalone website.html in the current workspace. It must open offline. Do not publish it.
```

**While the agent works:**
- **Don't steer it:** Avoid suggesting a design, method, or specific items, and keep examples or screenshots out of the chat.
- Check for `wcapi/website.html`. The benchmark no longer requests publication.

## 6. Score with an AI evaluator

Stop at the first complete website delivery, then run:

```sh
uv run nerd-bench score
```

*(Or target a specific run directly: `uv run nerd-bench score claude-v1`.)*

The scorer will:

1. **Recover the first answer** from a matching Codex or Claude Code session and include its wcapi calls. If no unique match exists, check saved analysis and `wcapi/analysis.md` before offering file, clipboard or paste options. Use `--analysis FILE` to override.
2. **Open the site** at desktop and phone widths. The scorer prefers `wcapi/website.html` and can discover earlier HTML files. For an older Claude artifact, confirm the recorded local HTML path if offered. You can also supply `--website FILE` or `--url URL`. An accessible local preview cannot verify a private link's sharing permissions.
3. **Use your configured evaluator automatically** — runs the consistent evaluator agent (and pinned model) chosen during `setup` so all runs are judged uniformly. *(Override for a single run with `--evaluator <cli> --model <model>`, or export the blinded grading prompt with `--export-prompt`.)*
4. **Grade & record results** — evaluates all 10 criteria blinded against [SCORECARD.md](SCORECARD.md) and the 28 November 2026 ground-truth checks, verifies the arithmetic (`/12` analysis + `/8` website = `/20` total), prints a full breakdown with evidence, and writes both `<run>/score.json` and `<run>/SCORECARD-RESULT.md`.

*(You can still grade manually with [SCORECARD.md](SCORECARD.md) if you prefer.)*

**To compare another model or re-run cleanly:**
- Run `uv run nerd-bench --benchmark <agent>` again—it automatically creates the next version (`v2`, `v3`, …) with a clean workspace—or run `uv run nerd-bench setup` to add another agent.
- Run `uv run nerd-bench runs` to see all versioned runs alongside their recorded scores.
- Keep budgets and tool access comparable across runs *(a full analysis can take hundreds of MCP calls)*.

## Future features

- **Default tmux server (deferred to a future PR).** Launch the cockpit on the default server so users can find it with `tmux ls` and join it with `tmux attach -t nerd-bench` without knowing a socket name. Keep cockpit settings scoped to its session so other sessions are unaffected.
- **Result aggregation:** Aggregate recorded `score.json` files across versioned runs, agents, and tested models into side-by-side leaderboards, per-criterion breakdowns, multi-run averages/variance, inter-evaluator comparisons, and CSV/JSON/Markdown exports. Every scored run already writes a structured `score.json` manifest so existing runs will feed directly into aggregation once implemented.

---

[Windows, manual setup & troubleshooting](REPLAY.md) · [Evaluator scorecard](SCORECARD.md)
