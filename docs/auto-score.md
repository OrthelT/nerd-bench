# Auto-score

Use this opt-in workflow to run a benchmark without copying prompts or answers. A successful run uses **three agent turns and two evaluator calls**. The runner never approves publishing. Keep results for the new `local-html-staged-v1` protocol separate from older scores. The two prompts now specify filenames and require an offline site.

## Before starting

1. Follow [setup](../README.md#2-set-up-eval-environments). Configure Claude Code or Codex CLI and select an evaluator with a pinned model. Sign in to both CLIs. Use a new or unused workspace for each attempt.
2. Codex uses an isolated home per version. If login is required, use the path reported by setup, for example `CODEX_HOME="$HOME/nerd-runs/codex/v1/codex-home" codex login`. A newly provisioned version may need its own login. Check the version before retrying.
3. If Chromium isn't on PATH, run `uv run playwright install chromium`. To select a particular executable, set `NERD_BENCH_CHROMIUM` to its full path. Chromium must be able to start with its sandbox enabled.
4. Run one of these commands from the repository. An agent name chooses the next unused version. An exact run ID targets that version.

```sh
uv run nerd-bench auto-score claude
uv run nerd-bench auto-score codex-v1
uv run nerd-bench tmux start claude codex --auto-score --detached
```

In an existing cockpit press **A** and choose an agent. Press **D** in Scores for progress and diagnostics. Detach with **Ctrl+b d**. Killing the tmux session interrupts its workers. Outside tmux, `uv run nerd-bench runs` shows status and totals.

## Follow a run

The agent panes refresh once a second. They follow the run ID, including retries started outside tmux. Each pane shows the current step, elapsed time, next step, analysis score when available and final totals. To follow existing runs from another terminal, use their IDs from `uv run nerd-bench runs`.

```sh
uv run nerd-bench watch claude-v1 codex-v2
```

Press **Q** to leave this read-only view. During analysis and website creation, the monitor reads matching local session logs for tool names, counts and time since the last event. Counts cover recorded activity in the main session. Logs may be delayed or unavailable. A quiet interval can include model processing. Only the runner determines completion.

## Evidence and scoring

The connection check runs separately. It must return five distinct wcapi table timestamps dated 28 November 2026 through an actual tool call. Codex uses JSON events with workspace-write sandboxing. Claude uses stream JSON, the run's strict MCP configuration and noninteractive permissions for wcapi and the two submission files. Each turn has a 30-minute timeout. Each evaluator call has five minutes.

The analysis and website use the same conversation ID. The agent writes `analysis.md` and `website.html` inside `wcapi/`. The runner records completed turns, not terminal scrollback. Look beside `wcapi/` for the following files.

| File | Contents |
| --- | --- |
| `run.json` | Models, snapshot, protocol, phase, conversation ID and any failure reason |
| `outputs/check.json` | Check conversation and verified timestamps |
| `outputs/analysis.md`, `outputs/analysis.json` | Complete first reply, submitted analysis if present and wcapi call metadata |
| `outputs/grade1.json` | Six validated analysis marks saved before the website prompt |
| `outputs/website.json`, `outputs/delivery.md`, `outputs/website.html` | First completed delivery turn and frozen HTML when delivered |
| `outputs/viewer-0/` | Desktop and phone screenshots plus rendered text, widths, errors and sampled controls in `review.json` |
| `outputs/grade2.json` | Four validated website marks when a site is delivered |
| `score.json`, `SCORECARD-RESULT.md` | Combined result and evidence out of 20 |

Chromium renders local HTML in a fresh offline context without sibling files. It tries up to five controls per viewport. The evaluator receives rendered evidence and bounded source excerpts. Codex evaluators also receive the screenshots. **Sampled checks** leave links, additional controls and some layout issues for human inspection. A DOM change alone cannot establish correctness. The manual URL option loads a live site in a fresh session without clicking controls. Only use it for URLs you trust.

## Recovery

- **Blocked** means the snapshot could not be verified or accessed. Check MCP and start a new comparable version. No score is recorded.
- **Attention** means a phase failed or delivery needs review. Inspect the reason and files. Resume with `uv run nerd-bench auto-score claude-v1`. Saved phases are reused. After an interrupted or invalid model call, add `--retry` only if you accept another potential charge. A website file left by an interrupted turn cannot establish completion. Use a fresh version if the turn cannot be verified.
- For a completed turn with a question, URL or unexpected filename, inspect the first delivery. If a local HTML file was delivered, confirm it with `uv run nerd-bench auto-score claude-v1 --website /path/to/original.html`. This preserves the analysis marks and flags the selection. Never substitute a later revision. An explicit failure to produce a website receives zero website points.
- **Scored** runs can be reopened with the exact ID without another evaluator call. Use **S** or `uv run nerd-bench score RUN-ID` for interactive runs and other clients. To preview recovered evidence for a manual run without a model call, add `--export-prompt`. Review `eval-prompt.md` and the viewer files. Scoring an interactive run again replaces its saved score.

## Testing

Run `uv run python -m unittest discover -s tests -v`. Set `NERD_BENCH_BROWSER_TEST=1` to include the Chromium integration test. Fixtures use temporary workspaces, simulated CLI events and the custom evaluator hook. They require no model credits.
